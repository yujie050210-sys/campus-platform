"""T12/T13/T15 on disposable local copies, including pre-upgrade recovery."""
from hashlib import sha256
from pathlib import Path
import shutil

from alembic import command
import pytest
import sqlalchemy as sa

from app.core import database_lifecycle as lifecycle, migrations as m, schema_contract
from tests.test_schema_admission import build_workspace, sql, SCHOOL, WORKSPACE_ID


def _bound_copy(path, *, demo=False):
    build_workspace(path, m.REV_0016, demo=demo)
    sql(path, "INSERT INTO project(id,owner_id,name,is_default,created_at,updated_at) "
              "VALUES(1,42,'默认项目',1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)")


def _downgrade(conn):
    config = m._build_config()
    m._attach(config, conn)
    command.downgrade(config, m.REV_0016)


@pytest.mark.parametrize("blocker", ["none", "scope", "receipt", "turn"])
def test_T12_structural_downgrade(tmp_path, blocker):
    path = tmp_path / "copy.db"
    _bound_copy(path)
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.connect() as conn:
        with conn.begin():
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            conn.exec_driver_sql("""
                INSERT INTO conversation(id,user_id,scope,title,created_at,last_message_at,project_id,context_mode)
                VALUES(5,42,'campus','历史',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,1,'per_turn')
            """)
            conn.exec_driver_sql("""
                INSERT INTO message(id,conversation_id,role,request_id,content,reason_code,query_snapshot_json,
                    latency_json,config_snapshot_json,created_at)
                VALUES(1,5,'user','test','问题','','{}','{}','{}',CURRENT_TIMESTAMP),
                      (2,5,'assistant','test','回答','OK','{}','{}','{}',CURRENT_TIMESTAMP)
            """)
            conn.exec_driver_sql("INSERT INTO project_source(project_id,kind,source_id,version) VALUES(1,'file','7','8')")
        original = conn.exec_driver_sql("SELECT * FROM conversation").all()
        conn.rollback()
        assert m.ensure_current(conn).revision == m.REV_0017
        assert conn.exec_driver_sql("SELECT * FROM conversation").all() == original
        assert conn.exec_driver_sql("SELECT revision FROM project").scalar_one() == 1
        assert conn.exec_driver_sql("SELECT count(*) FROM project_source").scalar_one() == 1
        conn.rollback()
        with conn.begin():
            if blocker == "scope":
                conn.exec_driver_sql("UPDATE conversation SET scope='project'")
            elif blocker == "receipt":
                conn.exec_driver_sql("""
                    INSERT INTO mutation_record(user_id,action,key,request_hash,status,result_json,resource_refs_json,created_at)
                    VALUES(42,'conversation.turn','test',?,'invalidated','','[]',CURRENT_TIMESTAMP)
                """, ("a" * 64,))
            elif blocker == "turn":
                insert = """INSERT INTO conversation_turn(owner_id,project_id,conversation_id,client_request_id,
                    project_revision,user_message_id,assistant_message_id,request_hash,assembly_version,assembly_json,
                    assembly_hash,created_at) VALUES(42,1,5,'test',1,1,2,?,1,?,?,CURRENT_TIMESTAMP)"""
                with pytest.raises(sa.exc.IntegrityError):
                    conn.exec_driver_sql(insert, ("a" * 64, "中" * 87382, "b" * 64))
                conn.exec_driver_sql(insert, ("a" * 64, "中" * 87381 + "a", "b" * 64))
                with pytest.raises(sa.exc.IntegrityError):
                    conn.exec_driver_sql("DELETE FROM project WHERE id=1")
            if blocker == "none":
                _downgrade(conn)
                assert m._schema_fingerprint(m._reflect_business_schema(sa.inspect(conn))) == (
                    schema_contract.SCHEMA_FINGERPRINTS[m.REV_0016])
                assert conn.exec_driver_sql("SELECT * FROM conversation").all() == original
            else:
                with pytest.raises(RuntimeError, match="阻止降级"):
                    _downgrade(conn)
                assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == m.REV_0017
                assert "conversation_turn" in sa.inspect(conn).get_table_names()
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    engine.dispose()


def test_T12_snapshot_check_drift(tmp_path):
    path = tmp_path / "drift.db"
    build_workspace(path, m.REV_0017)
    with sa.create_engine(f"sqlite:///{path}").begin() as conn:
        conn.exec_driver_sql("PRAGMA writable_schema=ON")
        conn.exec_driver_sql("UPDATE sqlite_schema SET sql=replace(sql,'262144','262145') WHERE name='conversation_turn'")
        conn.exec_driver_sql("PRAGMA writable_schema=OFF")
    with pytest.raises(m.SchemaMismatchError, match="conversation_turn CHECK"):
        schema_contract.inspect_serve_workspace(path, demo=False, school_id=SCHOOL)


def test_T13_restore_bound_copy_and_originals(tmp_path):
    source = tmp_path / "source"
    path = source / "app.db"
    _bound_copy(path, demo=True)
    original = source / "files" / "synthetic.txt"
    original.parent.mkdir()
    original.write_text("合成原文", encoding="utf-8")
    digest = sha256(original.read_bytes()).hexdigest()
    sql(path, "INSERT INTO document(id,scope,owner_id,title,status,category,is_demo,created_at) "
              "VALUES(8,'personal',42,'资料','active','资料',1,CURRENT_TIMESTAMP)")
    sql(path, """INSERT INTO document_version(id,document_id,version_no,status,file_name,file_path,file_hash,file_type,
                  publisher,source_url,departments_json,grades_json,chunk_count,embedding_dimension,build_state,
                  needs_ocr,error_message,withdraw_reason,is_demo,created_at,updated_at)
                  VALUES(9,8,1,'ready','synthetic.txt','synthetic.txt',?,'txt','','','[]','[]',1,1,'succeeded',
                         0,'','',1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""", (digest,))
    sql(path, "INSERT INTO project_source(project_id,kind,source_id,version) VALUES(1,'file','8','9')")
    sql(path, "INSERT INTO conversation(id,user_id,scope,title,created_at,last_message_at,project_id,context_mode) "
              "VALUES(6,42,'personal','存量',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,1,'per_turn')")
    sql(path, "INSERT INTO message(conversation_id,role,request_id,content,reason_code,query_snapshot_json,"
              "latency_json,config_snapshot_json,created_at) VALUES(6,'user','test','历史','','{}','{}','{}',CURRENT_TIMESTAMP)")
    tables = ("user", "project", "project_source", "conversation", "message", "document", "document_version")
    expected = {table: sql(path, f'SELECT * FROM "{table}"') for table in tables}
    backup = lifecycle.create_sqlite_backup(path, source / "backups")
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.connect() as conn:
        assert m.ensure_current(conn).revision == m.REV_0017
    engine.dispose()
    destination = tmp_path / "restored"
    destination.mkdir()
    restored = lifecycle.restore_sqlite_backup(backup, destination / "app.db")
    shutil.copytree(original.parent, destination / "files")
    assert sql(restored, "SELECT version_num FROM alembic_version") == [(m.REV_0016,)]
    assert sql(restored, "PRAGMA foreign_key_check") == []
    assert sql(restored, "PRAGMA integrity_check") == [("ok",)]
    assert schema_contract.inspect_serve_workspace(restored, demo=True, school_id=SCHOOL).owner == (
        schema_contract.Owner(42, WORKSPACE_ID, 4))
    for table in tables:
        assert sql(restored, f'SELECT * FROM "{table}"') == expected[table]
    filename, checksum = sql(restored, "SELECT file_path,file_hash FROM document_version")[0]
    assert sha256((destination / "files" / filename).read_bytes()).hexdigest() == checksum == digest


def test_T15_default_restore_expectations():
    script = (Path(__file__).resolve().parents[2] / "deploy/scripts/backup.sh").read_text()
    assert 'EXPECTED_HEAD="${EXPECTED_HEAD:-0017_turn_context}"' in script
    assert 'EXPECTED_TABLES="${EXPECTED_TABLES:-48}"' in script
