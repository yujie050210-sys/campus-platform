"""M1-A 默认 SQLite 验证；真实 PostgreSQL 行为由 pg_checks 显式执行。"""
from __future__ import annotations

import json
from pathlib import Path

import sqlalchemy as sa
import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session


def test_lock_classifier_native_codes_and_safe_text_fallback():
    from app.core import db_locks

    for state in ("55P03", "40P01"):
        for attribute in ("pgcode", "sqlstate"):
            origin = Exception("native PostgreSQL lock")
            setattr(origin, attribute, state)
            assert db_locks.is_lock_contention(OperationalError("SELECT", {}, origin))
    for name in ("LockNotAvailable", "DeadlockDetected"):
        assert db_locks.is_lock_contention(type(name, (Exception,), {})("native"))
    for code in (5, 6, 262):
        origin = Exception("native SQLite lock")
        origin.sqlite_errorcode = code
        assert db_locks.is_lock_contention(origin)
    for text in ("database is locked", "database table is locked: sample", "deadlock", "deadlock detected", "lock timeout while updating"):
        assert db_locks.is_lock_contention(Exception(text))
    origin = Exception("no such table: database is locked")
    origin.sqlite_errorcode = 1
    assert not db_locks.is_lock_contention(origin)
    assert not db_locks.is_lock_contention(Exception("idempotency key database is locked"))
    assert not db_locks.is_lock_contention(OperationalError("INSERT", {"key": "database is locked"}, Exception("unique constraint")))


def test_write_transaction_sqlite_literal_and_postgres_noop():
    from app.core import db_locks

    engine = sa.create_engine("sqlite://")
    statements = []
    sa.event.listen(engine, "before_cursor_execute", lambda c, cur, statement, p, ctx, many: statements.append(statement))
    with Session(engine) as db:
        db_locks.begin_write_tx(db)
        assert statements == ["BEGIN IMMEDIATE"]
        db.rollback()
    class PostgresSession:
        def get_bind(self):
            return type("Bind", (), {"dialect": type("Dialect", (), {"name": "postgresql"})()})()
        def execute(self, *args, **kwargs):
            raise AssertionError("PG begin_write_tx must not issue SQL")
    db_locks.begin_write_tx(PostgresSession())
    engine.dispose()


def test_postgres_default_normalization_preserves_sqlite_and_nonpk_sequences():
    from app.core import migrations as m

    pairs = [("'0'::integer", "0"), ("''::character varying", "''"),
             ("'[]'::text", "'[]'"),
             ("now()", "CURRENT_TIMESTAMP"), ("'4.0'::character varying", "'4.0'")]
    for actual, expected in pairs:
        assert m._normalize_server_default(actual, dialect="postgresql") == m._normalize_server_default(expected)
    for actual, expected in [("false", "0"), ("true", "1")]:
        assert m._normalize_server_default(actual, dialect="postgresql", is_boolean=True) == m._normalize_server_default(expected, is_boolean=True)
        assert m._normalize_server_default(actual, dialect="postgresql", is_boolean=False) != m._normalize_server_default(expected, is_boolean=False)
    sequence = "nextval('user_id_seq'::regclass)"
    assert m._normalize_server_default(sequence, dialect="postgresql", is_pk=True) == m._DEFAULT_NONE
    assert m._normalize_server_default(sequence, dialect="postgresql", is_pk=False) != m._DEFAULT_NONE
    assert m._normalize_type("TIMESTAMP WITHOUT TIME ZONE") == "DATETIME"
    assert m._normalize_type("TIMESTAMP WITH TIME ZONE") == "DATETIME"


def test_sqlite_and_postgres_index_parsers_agree_on_partial_predicate():
    from app.core import migrations as m

    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE message (conversation_id INTEGER, request_id TEXT, role TEXT)")
        conn.exec_driver_sql("CREATE UNIQUE INDEX uq_message_assistant_request ON message (conversation_id, request_id) WHERE role = 'assistant'")
        expected = m._sqlite_master_indexes(sa.inspect(conn), "message")
    class Result:
        def fetchall(self):
            return [("uq_message_assistant_request", "CREATE UNIQUE INDEX uq_message_assistant_request ON public.message USING btree (conversation_id, request_id) WHERE ((role)::text = 'assistant'::text)", False)]
    class Bind:
        def execute(self, *args, **kwargs):
            return Result()
    inspector = type("Inspector", (), {"bind": Bind()})()
    assert m._pg_index_defs(inspector, "message") == expected
    engine.dispose()


def test_head_schema_matches_models_and_seed_has_exact_contract():
    from app.core import migrations as m
    from app.core.db import Base

    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            assert m._compare(m._head_schema(), m._reflect_business_schema(sa.inspect(conn))) == []
        seed = json.loads((Path(__file__).resolve().parents[1] / "migrations/seeds/schools_v1.json").read_text(encoding="utf-8"))
        assert len(seed["items"]) == seed["meta"]["dedup_count"] == 2593
        assert all(set(item) == {"id", "code", "name", "province", "city"} for item in seed["items"])
        assert len({item["name"] for item in seed["items"]}) == 2593
        assert len({item["code"] for item in seed["items"]}) == 2593
    finally:
        engine.dispose()


def test_school_backfill_uuid_defaults_and_sqlite_downgrades():
    from alembic import command
    from app.core import migrations as m

    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            config = m._build_config()
            m._attach(config, conn)
            command.upgrade(config, m.REV_0008)
            conn.exec_driver_sql("INSERT INTO user VALUES (101,'m1a-old','hash','student','合成','合成学院','2023','active','2026-01-01')")
            for row_id, scope in [(201, "campus"), (202, "personal")]:
                conn.execute(sa.text("INSERT INTO document (id,title,category,scope,owner_id,is_demo,status,created_at) VALUES (:id,'合成文档','测试',:scope,101,0,'active','2026-01-01')"), {"id": row_id, "scope": scope})
            conn.exec_driver_sql("INSERT INTO chat_room (id,name,description,is_open,last_seq) VALUES (301,'合成房间','',1,0)")
            for row_id in (401, 402):
                conn.execute(sa.text("INSERT INTO study_task (id,owner_id,title,scheduled_date,status,priority,estimated_minutes,version,created_at,updated_at) VALUES (:id,101,'合成任务','2026-01-01','todo','normal',30,1,'2026-01-01','2026-01-01')"), {"id": row_id})
            command.upgrade(config, m.REV_0009)
            assert conn.exec_driver_sql('SELECT school_id,major,school_verified_type,target_track FROM "user"').one() == (3442, "", "self_selected", "")
            assert conn.exec_driver_sql("SELECT school_id FROM document ORDER BY id").fetchall() == [(3442,), (None,)]
            assert conn.exec_driver_sql("SELECT school_id,room_kind FROM chat_room").one() == (3442, "campus")
            tasks = conn.exec_driver_sql("SELECT client_uuid,sync_seq,kind FROM study_task ORDER BY id").fetchall()
            assert all(uuid and seq == 0 and kind == "task" for uuid, seq, kind in tasks)
            assert len({row[0] for row in tasks}) == 2
            assert conn.exec_driver_sql("SELECT COUNT(*) FROM school").scalar() == 2593
            assert conn.exec_driver_sql("SELECT id,name FROM school WHERE has_campus_kb=1").fetchall() == [(3442, "重庆文理学院")]
            command.downgrade(config, m.REV_0004)
            assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() == m.REV_0004
            assert not {"school", "user_preference", "user_llm_setting", "sync_op_log"} & set(sa.inspect(conn).get_table_names())
            command.upgrade(config, m.REV_0009)
            command.downgrade(config, m.BASELINE_REVISION)
            assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() == m.BASELINE_REVISION
            assert len(m._reflect_business_schema(sa.inspect(conn)).tables) == 26
    finally:
        engine.dispose()


def test_sqlite_message_partial_unique_and_llm_mode_check():
    from app.core import migrations as m

    engine = sa.create_engine("sqlite://")
    try:
        with engine.connect() as conn:
            m.ensure_current(conn)
            conn.rollback()
            names = {row[1] for row in conn.exec_driver_sql("PRAGMA index_list(message)")}
            assert "uq_message_assistant_request" in names
            conn.exec_driver_sql("INSERT INTO user (id,username,password_hash,role,display_name,department,grade,status,created_at,school_id,major,graduation_year,school_verified_type,school_changed_at,target_track,workspace_id,workspace_generation,workspace_is_demo) VALUES (1,'m1a','hash','student','合成','','','active','2026-01-01',NULL,'',NULL,'self_selected',NULL,'',NULL,1,0)")
            conn.exec_driver_sql("INSERT INTO conversation (id,user_id,scope,title,created_at,last_message_at) VALUES (1,1,'campus','合成','2026-01-01','2026-01-01')")
            sql = "INSERT INTO message (conversation_id,request_id,role,content,answer_status,reason_code,query_snapshot_json,config_snapshot_json,latency_json,created_at) VALUES (1,'same',:role,'','','','{}','{}','{}','2026-01-01')"
            conn.execute(sa.text(sql), {"role": "user"})
            conn.execute(sa.text(sql), {"role": "assistant"})
            with pytest.raises(IntegrityError):
                with conn.begin_nested():
                    conn.execute(sa.text(sql), {"role": "assistant"})
            with pytest.raises(IntegrityError):
                with conn.begin_nested():
                    conn.exec_driver_sql("INSERT INTO user_llm_setting (user_id,mode) VALUES (1,'invalid')")
    finally:
        engine.dispose()


def test_0008_sqlite_ddl_fixture_is_byte_equivalent():
    from alembic import command
    from app.core import migrations as m

    expected = json.loads((Path(__file__).parent / "fixtures/ddl_before_0009.json").read_text(encoding="utf-8"))
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            config = m._build_config()
            m._attach(config, conn)
            command.upgrade(config, m.REV_0008)
            rows = conn.exec_driver_sql("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
            actual = [list(row) for row in rows]
            assert actual == expected
    finally:
        engine.dispose()
