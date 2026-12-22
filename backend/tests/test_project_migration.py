"""0016 project migration, downgrade and relational integrity."""
from alembic import command
import pytest
import sqlalchemy as sa

from app.core import migrations as m


@pytest.fixture
def old_db(tmp_path):
    engine = sa.create_engine(sa.URL.create("sqlite", database=str(tmp_path / "0015.db")))

    @sa.event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi, record):
        dbapi.execute("PRAGMA foreign_keys=ON")

    try:
        with engine.connect() as conn:
            m._run_upgrade_to(conn, m.REV_0015)
            with conn.begin():
                conn.exec_driver_sql("""
                    INSERT INTO user (id, username, password_hash, role, display_name, department, grade, status, created_at)
                    VALUES
                    (19, 'test-19', '!', 'student', '二', '', '', 'active', '2026-12-02'),
                    (4, 'test-4', '!', 'student', '一', '', '', 'active', '2026-11-01')
                """)
                conn.exec_driver_sql("""
                    INSERT INTO conversation (id, user_id, scope, title, created_at, last_message_at, deleted_at)
                    VALUES
                    (90, 19, 'campus', '旧校园会话', '2026-12-02', '2026-12-03', NULL),
                    (17, 4, 'study', '旧学习会话', '2026-11-01', '2026-11-05', NULL),
                    (42, 4, 'personal', '旧软删除会话', '2026-11-01', '2026-11-07', '2026-11-08')
                """)
                conn.exec_driver_sql("""
                    INSERT INTO message (id, conversation_id, request_id, role, content, reason_code,
                                         query_snapshot_json, config_snapshot_json, latency_json, created_at)
                    VALUES (75, 17, 'existing', 'user', '旧消息', '', '{}', '{}', '{}', '2026-11-05')
                """)
            yield conn
    finally:
        engine.dispose()


def test_0015_roundtrip_preserves_existing_conversations_and_messages(old_db):
    conn = old_db
    columns = "id, user_id, scope, title, created_at, last_message_at, deleted_at"
    before = conn.exec_driver_sql(f"SELECT {columns} FROM conversation ORDER BY id").all()
    message = conn.exec_driver_sql("SELECT * FROM message WHERE id=75").one()
    schema_before = m._reflect_business_schema(sa.inspect(conn))
    conn.rollback()

    upgraded = m.ensure_current(conn)
    assert (upgraded.action, upgraded.revision, upgraded.tables) == ("upgraded", m.REV_0016, 47)
    assert conn.exec_driver_sql(f"SELECT {columns} FROM conversation ORDER BY id").all() == before
    assert conn.exec_driver_sql("""
        SELECT c.id, p.owner_id, p.is_default, p.name, c.context_mode
        FROM conversation c JOIN project p ON p.id = c.project_id ORDER BY c.id
    """).all() == [(17, 4, 1, "默认项目", "legacy"), (42, 4, 1, "默认项目", "legacy"), (90, 19, 1, "默认项目", "legacy")]
    assert conn.exec_driver_sql("SELECT owner_id FROM project ORDER BY id").scalars().all() == [4, 19]
    assert conn.exec_driver_sql("SELECT * FROM message WHERE id=75").one() == message
    assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    conn.rollback()

    cfg = m._build_config()
    m._attach(cfg, conn)
    with conn.begin():
        command.downgrade(cfg, m.REV_0015)
        assert m._compare(schema_before, m._reflect_business_schema(sa.inspect(conn))) == []
        assert conn.exec_driver_sql(f"SELECT {columns} FROM conversation ORDER BY id").all() == before
        assert conn.exec_driver_sql("SELECT * FROM message WHERE id=75").one() == message
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    assert m.ensure_current(conn).revision == m.REV_0016


def test_project_constraints_and_deletion_keep_conversation_and_original(old_db):
    conn = old_db
    m.ensure_current(conn)
    with conn.begin():
        project_id = conn.exec_driver_sql("SELECT project_id FROM conversation WHERE id = 17").scalar_one()
        conn.exec_driver_sql("""
            INSERT INTO project_source(project_id, kind, source_id, version)
            VALUES (?, 'file', '23', '77')
        """, (project_id,))
        for statement, args in [
            ("INSERT INTO project(owner_id, name, is_default, created_at, updated_at) VALUES (4, 'duplicate', true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)", ()),
            ("INSERT INTO project_source(project_id,kind,source_id,version) VALUES (?, 'file', '23', '88')", (project_id,)),
            ("UPDATE project SET is_default=2 WHERE id=?", (project_id,)),
            ("UPDATE conversation SET context_mode='invalid' WHERE id=17", ()),
            ("UPDATE project_source SET kind='invalid' WHERE project_id=?", (project_id,)),
            ("UPDATE project_source SET mode='invalid' WHERE project_id=?", (project_id,)),
            ("UPDATE conversation SET project_id=999999 WHERE id=17", ()),
        ]:
            with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                conn.exec_driver_sql(statement, args)
        conn.exec_driver_sql("DELETE FROM project WHERE id=?", (project_id,))
        assert conn.exec_driver_sql("SELECT count(*) FROM project_source").scalar_one() == 0
        assert conn.exec_driver_sql("SELECT project_id, context_mode FROM conversation WHERE id=17").one() == (None, "legacy")
        assert conn.exec_driver_sql("SELECT content FROM message WHERE id=75").scalar_one() == "旧消息"
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []


def test_admission_rejects_drift_in_context_check_literal(old_db):
    conn = old_db
    m.ensure_current(conn)
    with conn.begin():
        schema_version = conn.exec_driver_sql("PRAGMA schema_version").scalar_one()
        conn.exec_driver_sql("PRAGMA writable_schema=ON")
        conn.exec_driver_sql("""
            UPDATE sqlite_schema SET sql = replace(sql, 'per_turn', 'per_ turn')
            WHERE type = 'table' AND name = 'conversation'
        """)
        conn.exec_driver_sql(f"PRAGMA schema_version={schema_version + 1}")
        conn.exec_driver_sql("PRAGMA writable_schema=OFF")
    with pytest.raises(m.SchemaMismatchError, match="ck_conversation_context_mode drift"):
        m.ensure_current(conn)


def test_0015_upgraded_conversation_is_available_at_legacy_api(old_db, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    from app import main
    from app.core import database_lifecycle, db
    from tests.conftest import owner_session

    with old_db.begin():
        old_db.exec_driver_sql('DELETE FROM "user" WHERE id=19')
        old_db.exec_driver_sql("""
            UPDATE "user" SET username='local-owner', school_id=3442,
                workspace_id='f93804d6-a212-4cca-acd0-5e6ce9cd340b'
            WHERE id=4
        """)
    engine = old_db.engine
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(main, "SessionLocal", sessions)
    monkeypatch.setattr(db, "SessionLocal", sessions)
    monkeypatch.setattr(main, "init_db", lambda: database_lifecycle.initialize_database(engine))
    app = main.create_app(startup_context={"testing": True, "port": 8000, "demo": False, "allow_create": False})
    origin = "http://127.0.0.1:8000"
    with TestClient(app, base_url=origin, headers={"Origin": origin}) as client:
        owner_session(client)
        project, = client.get("/api/v1/projects").json()["items"]
        assert project["is_default"]
        response = client.get("/api/v1/conversations")
        assert response.status_code == 200, response.text
        conversation, = response.json()["items"]
        assert conversation == {
            "id": 17, "scope": "study", "title": "旧学习会话",
            "project_id": project["id"], "context_mode": "legacy",
            "created_at": "2026-11-01T00:00:00Z", "last_message_at": "2026-11-05T00:00:00Z",
            "message_count": None,
        }
        detail = client.get("/api/v1/conversations/17")
        assert detail.status_code == 200, detail.text
        assert detail.json()["conversation"] == conversation
        assert detail.json()["messages"][0]["content"] == "旧消息"
