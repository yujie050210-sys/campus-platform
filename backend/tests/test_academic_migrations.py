"""B08-B1 迁移验收（c5）：0003→0004 无损、0001/head 表数、旧模型不变、九基线。

所有数据库都在 ``tmp_path`` 或进程内内存库；不读 .env/真实业务库。
"""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.core import migrations as M
from app.core.db import Base
from app.core.migrations import (
    BASELINE_REVISION,
    HEAD_REVISION,
    MID_REVISION,
    REV_0003,
    REV_0004,
    REV_0005, REV_0006, REV_0007, REV_0008, REV_0009, REV_0010,
    SchemaMismatchError,
    UnsupportedRevisionError,
    ensure_baseline,
    ensure_current,
)
from app.db import models  # noqa: F401 - 注册 Base.metadata

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
MIGRATIONS_DIR = BACKEND_DIR / "migrations"
REMOVED_TABLES = {"feed_share", "chat_room", "chat_message", "chat_report", "chat_restriction", "room_event"}
NEW_TABLES = {
    "citation_click_log", "eval_candidate",
    "user_notification",
    "retrieval_ticket_use",
    "document_section", "document_cross_ref",
    "academic_import_batch",
    "academic_import_record",
    "course_meeting",
    "grade_attempt",
    "academic_import_audit",
    "academic_term_calendar",
    "academic_calendar_event",
    "academic_bell_schedule", "academic_graduation_rule", "track_target", "track_school_rule",
    "school", "user_preference", "user_llm_setting", "sync_op_log",
    "personal_wiki_page", "personal_wiki_source", "wiki_compile_task",
}
NINE_BASELINES = {
    'backend/app/core/idempotency.py': '6f49f1dcd48e9aa340f6455eb9b46035a61f122c6723515de335090b7b3c8d05',
    'backend/app/core/errors.py': 'a619ece810f8d91ff018463c1afca2f6aa2fb3b3f93930a9b0db9ba1c7e9a143',
    'backend/app/core/db.py': '8e1199a57d8fea4fd69ae6303438e01564abb156af294e078d75f76ee57db212',
    'backend/app/core/database_lifecycle.py': '7f0d6f8d1c1320906aed8b033a9e46bd278a867d5f972ba48df1e44c17368d77',
    'backend/tests/conftest.py': '33308983edd1643d6ed37ff0601ef77c867defd93d6edc1e66118636923b1889',
    'backend/migrations/versions/0001_baseline.py': '3d2edd94d5e0ed36048f1f3ad71e24a6ad21eb591bf4a8df9f81f5f2229b17dc',
    'backend/migrations/versions/0002_transaction_foundation.py': '92460217dfa448728b0d5bc9912b7cd79fded3277be25b98d25460262b38c476',
    'backend/migrations/versions/0003_task_planned_start_time.py': '032fd474fe7293a953cc8d0dde2c2b641a533c3cecdd2916bbf1ec96333c757e',
    'backend/requirements.txt': '669aeef6c083367888aba25173b751eabef0e0b53c7431a15c029d90b401ee27',
}


# ---------------------------------------------------------------------------
# 私有库工具
# ---------------------------------------------------------------------------
_M1A_COLUMNS = {
    "document_version": {"parser_version", "embedding_model"},
    "document_chunk": {"section_id", "span_start", "span_end"},
    "user": {"workspace_id", "workspace_generation", "workspace_is_demo", "school_id", "major", "graduation_year", "school_verified_type", "school_changed_at", "target_track"},
    "document": {"school_id"}, "chat_room": {"school_id", "room_kind"},
    "academic_graduation_rule": {"school_id"}, "academic_term_calendar": {"school_id"},
    "academic_bell_schedule": {"school_id"},
    "study_plan": {"client_uuid", "deleted_at", "sync_seq"},
    "study_task": {"client_uuid", "deleted_at", "sync_seq", "kind", "due_at"},
    "focus_session": {"client_uuid", "deleted_at", "sync_seq"},
    "daily_checkin": {"client_uuid", "deleted_at", "sync_seq"},
}


def _project_to_reference(table: M._Table, ref: M._Table) -> M._Table:
    return M._Table(
        name=table.name, columns={name: column for name, column in table.columns.items() if name in ref.columns},
        foreign_keys=tuple(fk for fk in table.foreign_keys if fk in ref.foreign_keys),
        uniques=tuple(uq for uq in table.uniques if uq in ref.uniques),
        indexes=tuple(ix for ix in table.indexes if ix in ref.indexes),
    )


def _assert_m1a_additions(actual: M._Table, ref: M._Table) -> None:
    columns = _M1A_COLUMNS.get(actual.name, set())
    assert set(actual.columns) - set(ref.columns) == columns
    assert _project_to_reference(actual, ref) == ref
    expected_fk = {M._ForeignKey(("school_id",), "school", ("id",), "SET NULL")} if "school_id" in columns else set()
    if "section_id" in columns:
        expected_fk.add(M._ForeignKey(("section_id",), "document_section", ("id",), "SET NULL"))
    assert set(actual.foreign_keys) - set(ref.foreign_keys) == expected_fk
    assert set(actual.uniques) - set(ref.uniques) == set()
    expected_indexes = {M._Index((name,), False) for name in columns & {"school_id", "client_uuid", "sync_seq", "section_id"}}
    if actual.name == "message":
        expected_indexes.add(M._Index(("conversation_id", "request_id"), True, "WHERE role = 'assistant'"))
    if actual.name == "chat_message":
        expected_indexes.add(M._Index(("room_id", "room_seq"), True))
    if actual.name == "room_event":
        expected_indexes.add(M._Index(("room_id", "seq"), True))
    if actual.name == "chat_room":
        expected_indexes.add(M._Index(("school_id", "room_kind"), True, "WHERE school_id IS NOT NULL"))
        expected_indexes.add(M._Index(("room_kind",), True, "WHERE school_id IS NULL AND room_kind IN ('national','national_feed')"))
    assert set(actual.indexes) - set(ref.indexes) == expected_indexes


def _engine(path: Path) -> sa.Engine:
    return sa.create_engine(f"sqlite:///{path.as_posix()}", future=True)


def _config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return config


def _upgrade_to(path: Path, target: str) -> None:
    engine = _engine(path)
    try:
        with engine.connect() as connection:
            config = _config()
            config.attributes["connection"] = connection
            with connection.begin():
                command.upgrade(config, target)
    finally:
        engine.dispose()


def _ensure_current(path: Path):
    engine = _engine(path)
    try:
        with engine.connect() as connection:
            return ensure_current(connection)
    finally:
        engine.dispose()


def _ensure_baseline(path: Path):
    engine = _engine(path)
    try:
        with engine.connect() as connection:
            return ensure_baseline(connection)
    finally:
        engine.dispose()


def _table_names(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as raw:
        return sorted(
            row[0]
            for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if not row[0].startswith("sqlite_")
        )


def _business_tables(path: Path) -> list[str]:
    return [name for name in _table_names(path) if name != "alembic_version"]


def _version(path: Path) -> str:
    with closing(sqlite3.connect(path)) as raw:
        return raw.execute("SELECT version_num FROM alembic_version").fetchone()[0]


def _integrity(path: Path) -> tuple[str, list]:
    with closing(sqlite3.connect(path)) as raw:
        integrity = raw.execute("PRAGMA integrity_check").fetchone()[0]
        foreign = raw.execute("PRAGMA foreign_key_check").fetchall()
    return integrity, foreign


def _master_rows(path: Path, tables: set[str]) -> list[tuple]:
    with closing(sqlite3.connect(path)) as raw:
        rows = raw.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE tbl_name IN (%s) ORDER BY type, name" % ",".join("?" * len(tables)),
            sorted(tables),
        ).fetchall()
    return rows


def _all_rows(path: Path, tables: list[str]) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(path)) as raw:
        return {
            name: sorted(raw.execute(f'SELECT * FROM "{name}"').fetchall(), key=repr)
            for name in tables
        }


def _columns(path: Path, table: str) -> list[tuple]:
    with closing(sqlite3.connect(path)) as raw:
        return raw.execute(f'PRAGMA table_info("{table}")').fetchall()


def _seed_0003(path: Path) -> None:
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute(
            "INSERT INTO user (id, username, password_hash, role, display_name, department, "
            "grade, status, created_at) VALUES (7, 'loss_user', 'hash', 'student', '无损用户', "
            "'计算机', '2023', 'active', '2026-01-02 03:04:05')"
        )
        raw.execute(
            "INSERT INTO user_session (id, user_id, token_hash, csrf_token, created_at, "
            "expires_at, user_agent, ip_hint) VALUES (3, 7, 'tok', 'csrf', "
            "'2026-01-02 03:04:05', '2026-02-02 03:04:05', 'pytest', '127.0.0.1')"
        )
        raw.execute(
            "INSERT INTO study_plan (id, owner_id, title, goal, start_date, end_date, "
            "daily_minutes, status, version, created_at, updated_at) VALUES (11, 7, '计划', "
            "'目标', '2026-01-01', '2026-03-01', 45, 'active', 4, "
            "'2026-01-02 03:04:05', '2026-01-03 00:00:00')"
        )
        raw.execute(
            "INSERT INTO study_task (id, owner_id, plan_id, title, scheduled_date, "
            "planned_start_time, estimated_minutes, priority, status, completed_at, version, "
            "created_at, updated_at) VALUES (21, 7, 11, '任务', '2026-06-15', '09:30:00', 25, "
            "'high', 'done', '2026-06-15 10:00:00', 3, '2026-01-02 03:04:05', "
            "'2026-01-03 00:00:00')"
        )
        raw.execute(
            "INSERT INTO task_event (id, task_id, owner_id, kind, local_date, created_at) "
            "VALUES (31, 21, 7, 'completed', '2026-06-15', '2026-06-15 10:00:00')"
        )
        raw.execute(
            "INSERT INTO focus_session (id, owner_id, task_id, status, target_minutes, "
            "started_at, ended_at, last_resumed_at, accumulated_seconds, version, client_key, "
            "created_at) VALUES (41, 7, 21, 'completed', 25, '2026-06-15 09:00:00', "
            "'2026-06-15 09:25:00', NULL, 1500, 2, 'focus-key', '2026-06-15 09:00:00')"
        )
        raw.execute(
            "INSERT INTO focus_interval (id, session_id, owner_id, start_at, end_at) VALUES "
            "(51, 41, 7, '2026-06-15 09:00:00', '2026-06-15 09:25:00')"
        )
        raw.execute(
            "INSERT INTO mutation_record (user_id, action, key, request_hash, result_json, "
            "created_at, status, expires_at, resource_refs_json) VALUES (7, 'legacy.action', "
            "'legacy-key', 'hash', '{\"ok\": true}', '2026-01-02 03:04:05', 'active', NULL, "
            "'[\"11\"]')"
        )
        raw.execute(
            "INSERT INTO daily_checkin (id, user_id, local_date, note, share_note, created_at) "
            "VALUES (61, 7, '2026-06-15', '打卡', 1, '2026-06-15 23:00:00')"
        )
        raw.commit()


# ---------------------------------------------------------------------------
# c5：空库全链 / 历史 0001
# ---------------------------------------------------------------------------
def test_c5_empty_database_runs_0001_to_0004_and_integrity(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    result = _ensure_current(path)
    assert (result.action, result.revision, result.tables) == ("created", HEAD_REVISION, 45)
    assert _version(path) == HEAD_REVISION
    names = _business_tables(path)
    assert len(names) == 45
    assert set(names) == {table.name for table in Base.metadata.sorted_tables}
    assert _integrity(path) == ("ok", [])

    again = _ensure_current(path)
    assert (again.action, again.revision, again.tables) == ("unchanged", HEAD_REVISION, 45)

    script = ScriptDirectory.from_config(_config())
    assert script.get_heads() == [HEAD_REVISION]
    chain = []
    current = script.get_revision(HEAD_REVISION)
    while current is not None:
        chain.append(current.revision)
        current = script.get_revision(current.down_revision) if current.down_revision else None
    assert chain == [HEAD_REVISION, "0014_m4b_community", "0013_m3d_personal_wiki", "0012_m3b_notifications", "0011_m2b_hybrid_rag", REV_0010, REV_0009, REV_0008, REV_0007, REV_0006, REV_0005, REV_0004, REV_0003, MID_REVISION, BASELINE_REVISION]

    baseline_path = tmp_path / "baseline.db"
    baseline = _ensure_baseline(baseline_path)
    assert (baseline.action, baseline.revision, baseline.tables) == (
        "created",
        BASELINE_REVISION,
        26,
    )
    assert len(_business_tables(baseline_path)) == 26


# ---------------------------------------------------------------------------
# c5：已填数据 0003→0004 无损（独立连接逐表逐行）
# ---------------------------------------------------------------------------
def test_c5_seeded_0003_upgrades_to_0004_without_loss(tmp_path: Path) -> None:
    path = tmp_path / "seeded.db"
    _upgrade_to(path, REV_0003)
    assert _version(path) == REV_0003
    old_tables = _business_tables(path)
    assert len(old_tables) == 26
    _seed_0003(path)
    before_rows = _all_rows(path, old_tables)
    before_master = _master_rows(path, set(old_tables))
    assert before_rows["user"] and before_rows["study_task"]

    result = _ensure_current(path)
    assert (result.action, result.revision, result.tables) == ("upgraded", HEAD_REVISION, 45)
    assert _version(path) == HEAD_REVISION
    old_tables = [name for name in old_tables if name not in REMOVED_TABLES]
    before_rows = {name: rows for name, rows in before_rows.items() if name not in REMOVED_TABLES}
    before_rows["daily_checkin"] = [tuple(False if i == 4 else v for i, v in enumerate(row)) for row in before_rows["daily_checkin"]]
    after_tables = _business_tables(path)
    assert set(after_tables) == set(old_tables) | NEW_TABLES
    assert set(after_tables) - set(old_tables) == NEW_TABLES

    after_rows = _all_rows(path, old_tables)
    old_reference = M._reference_schema(REV_0003)
    assert {
        name: [row[:len(old_reference.tables[name].columns)] for row in rows]
        for name, rows in after_rows.items()
    } == before_rows
    touched = set(_M1A_COLUMNS) | REMOVED_TABLES | {"message"}
    assert [row for row in _master_rows(path, set(old_tables)) if row[2] not in touched] == [
        row for row in before_master if row[2] not in touched
    ]
    verify_engine = _engine(path)
    try:
        with verify_engine.connect() as conn:
            actual = M._reflect_business_schema(sa.inspect(conn))
            for name in old_tables:
                _assert_m1a_additions(actual.tables[name], old_reference.tables[name])
            assert conn.execute(sa.text('SELECT school_id, major, school_verified_type, target_track FROM "user"')).fetchall() == [(3442, "", "self_selected", "")]
            assert conn.execute(sa.text("SELECT client_uuid, sync_seq, kind FROM study_task")).one()[1:] == (0, "task")
            assert conn.execute(sa.text("SELECT client_uuid FROM study_task")).scalar()
    finally:
        verify_engine.dispose()
    assert _integrity(path) == ("ok", [])

    with closing(sqlite3.connect(path)) as raw:
        task = raw.execute(
            "SELECT planned_start_time FROM study_task WHERE id=21"
        ).fetchone()
        assert task == ("09:30:00",)


def test_c5_0003_is_pure_add_column_and_targets_0003_itself(tmp_path: Path) -> None:
    path = tmp_path / "pure-0003.db"
    _upgrade_to(path, MID_REVISION)
    assert _version(path) == MID_REVISION
    tables_before = _business_tables(path)
    study_task_before = _columns(path, "study_task")
    master_before = _master_rows(path, set(tables_before))
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute(
            "INSERT INTO user (id, username, password_hash, role, display_name, department, "
            "grade, status, created_at) VALUES (5, 'pure_user', 'hash', 'student', '纯加列', "
            "'', '', 'active', '2026-01-01 00:00:00')"
        )
        raw.execute(
            "INSERT INTO study_task (id, owner_id, plan_id, title, scheduled_date, "
            "estimated_minutes, priority, status, version, created_at, updated_at) VALUES "
            "(9, 5, NULL, '旧任务', '2026-06-01', 25, 'normal', 'todo', 1, "
            "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
        )
        raw.commit()
    rows_before = _all_rows(path, ["study_task"])

    _upgrade_to(path, REV_0003)
    assert _version(path) == REV_0003
    assert _business_tables(path) == tables_before
    after_columns = _columns(path, "study_task")
    names_before = [row[1] for row in study_task_before]
    names_after = [row[1] for row in after_columns]
    assert names_after == names_before + ["planned_start_time"]
    planned = [row for row in after_columns if row[1] == "planned_start_time"][0]
    assert planned[2].upper() == "TIME" and planned[3] == 0
    assert _master_rows(path, set(tables_before)) != master_before  # 仅 task 表 DDL 变化
    for table, sql in [
        (row[1], row[3]) for row in master_before if row[0] == "table" and row[1] != "study_task"
    ]:
        current = [
            item[3]
            for item in _master_rows(path, {table})
            if item[0] == "table" and item[1] == table
        ][0]
        assert current == sql
    after_rows = _all_rows(path, ["study_task"])["study_task"]
    assert [row[: len(names_before)] for row in after_rows] == rows_before["study_task"]
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute(
            "SELECT planned_start_time FROM study_task WHERE id=9"
        ).fetchone()[0] is None


# ---------------------------------------------------------------------------
# c5：旧漂移/未知 revision 负例
# ---------------------------------------------------------------------------
def test_c5_drift_and_unknown_revision_are_rejected_without_writes(tmp_path: Path) -> None:
    drift = tmp_path / "drift.db"
    _upgrade_to(drift, REV_0003)
    with closing(sqlite3.connect(drift)) as raw:
        raw.execute("CREATE TABLE evil_extra (id INTEGER PRIMARY KEY, payload TEXT)")
        raw.commit()
    tables_before = _table_names(drift)
    master_before = _master_rows(drift, set(tables_before))
    with pytest.raises(SchemaMismatchError):
        _ensure_current(drift)
    assert _table_names(drift) == tables_before
    assert _master_rows(drift, set(tables_before)) == master_before
    assert _version(drift) == REV_0003

    missing = tmp_path / "missing.db"
    _upgrade_to(missing, REV_0003)
    with closing(sqlite3.connect(missing)) as raw:
        raw.execute("DROP TABLE task_event")
        raw.commit()
    tables_before = _table_names(missing)
    with pytest.raises(SchemaMismatchError):
        _ensure_current(missing)
    assert _table_names(missing) == tables_before
    assert _version(missing) == REV_0003

    unknown = tmp_path / "unknown.db"
    _upgrade_to(unknown, REV_0003)
    with closing(sqlite3.connect(unknown)) as raw:
        raw.execute("UPDATE alembic_version SET version_num='9999_unknown'")
        raw.commit()
    tables_before = _table_names(unknown)
    with pytest.raises(UnsupportedRevisionError):
        _ensure_current(unknown)
    assert _table_names(unknown) == tables_before
    assert _version(unknown) == "9999_unknown"


# ---------------------------------------------------------------------------
# c5：旧 26 模型不变 / 新 5 表精确
# ---------------------------------------------------------------------------
def test_c5_old_26_models_match_0003_reference_and_head_adds_exactly_five(tmp_path: Path) -> None:
    reference_0003 = M._reference_schema(REV_0003)
    reference_head = M._reference_schema(HEAD_REVISION)
    assert len(reference_0003.tables) == 26
    assert len(reference_head.tables) == 45
    assert set(reference_head.tables) - set(reference_0003.tables) == NEW_TABLES

    engine = sa.create_engine("sqlite://", future=True)
    try:
        Base.metadata.create_all(engine)
        with engine.connect() as connection:
            runtime = M._reflect_business_schema(sa.inspect(connection))
    finally:
        engine.dispose()

    old_names = set(reference_0003.tables) - REMOVED_TABLES
    assert {name: _project_to_reference(runtime.tables[name], reference_0003.tables[name]) for name in old_names} == {name: reference_0003.tables[name] for name in old_names}
    for name in old_names:
        _assert_m1a_additions(runtime.tables[name], reference_0003.tables[name])
    assert runtime.tables == reference_head.tables


# ---------------------------------------------------------------------------
# c5：五表约束、FK、级联、唯一/部分唯一
# ---------------------------------------------------------------------------
def test_c5_new_table_constraints_foreign_keys_and_cascades(tmp_path: Path) -> None:
    path = tmp_path / "constraints.db"
    assert _ensure_current(path).tables == 45

    with closing(sqlite3.connect(path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute(
            "INSERT INTO user (id, username, password_hash, role, display_name, department, "
            "grade, status, created_at) VALUES (7, 'constraint_user', 'hash', 'student', '约束', "
            "'', '', 'active', '2026-01-01 00:00:00')"
        )
        raw.execute(
            "INSERT INTO academic_import_batch (id, user_id, kind, source_profile, source_format, "
            "term, scope, status, preview_hash, adapter_version, base_revision, result_revision, "
            "identity_status, created_at, expires_at) VALUES (11, 7, 'schedule', 'p1_template', "
            "'json', '2026-2027-1', 'partial', 'previewed', 'hash', 'p1-v1', 0, NULL, "
            "'user_attested', '2026-01-01 00:00:00', '2026-01-01 00:30:00')"
        )
        raw.execute(
            "INSERT INTO academic_import_record (id, batch_id, payload_json, row_ref, record_key) "
            "VALUES (21, 11, '{}', 'records[0]', 's|[\"2026-2027-1\",\"课程\",1,1,\"1\"]')"
        )
        raw.execute(
            "INSERT INTO course_meeting (id, user_id, term, course_name, teacher, location, "
            "weekday, section_start, section_end, weeks_csv, source_batch_id, created_at, "
            "updated_at) VALUES (31, 7, '2026-2027-1', '课程', '教师', 'A101', 1, 1, 2, '1,2', "
            "11, '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
        )
        raw.execute(
            "INSERT INTO grade_attempt (id, user_id, term, course_name, course_kind, credit, "
            "score_raw, score_numeric, gpa, attempt_key, source_batch_id, created_at, updated_at) "
            "VALUES (41, 7, '2026-2027-1', '成绩课程', '必修', 2.5, '90', 90, 4.0, 'default', 11, "
            "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
        )
        raw.execute(
            "INSERT INTO academic_import_audit (id, user_id, batch_id, action, reason_code, "
            "record_count, created_at) VALUES (51, 7, 11, 'preview', NULL, 1, "
            "'2026-01-01 00:00:00')"
        )
        raw.commit()

        assert raw.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []

        with pytest.raises(sqlite3.IntegrityError):
            raw.execute(
                "INSERT INTO course_meeting (user_id, term, course_name, weekday, section_start, "
                "section_end, weeks_csv, created_at, updated_at) VALUES (7, '2026-2027-1', "
                "'课程', 1, 1, 3, '1,2', '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
            )
        raw.rollback()
        raw.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute(
                "INSERT INTO course_meeting (user_id, term, course_name, weekday, section_start, "
                "section_end, weeks_csv, created_at, updated_at) VALUES (7, 'T2', '课程', 0, 1, 2, "
                "'1', '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
            )
        raw.rollback()
        raw.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute(
                "INSERT INTO course_meeting (user_id, term, course_name, weekday, section_start, "
                "section_end, weeks_csv, created_at, updated_at) VALUES (7, 'T3', '课程', 1, 3, 2, "
                "'1', '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
            )
        raw.rollback()
        raw.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute(
                "INSERT INTO grade_attempt (user_id, term, course_name, credit, score_raw, "
                "attempt_key, created_at, updated_at) VALUES (7, 'T4', '课程', 30.01, '90', "
                "'default', '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
            )
        raw.rollback()
        raw.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute(
                "INSERT INTO grade_attempt (user_id, term, course_name, score_raw, attempt_key, "
                "created_at, updated_at) VALUES (7, '2026-2027-1', '成绩课程', '80', 'default', "
                "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
            )
        raw.rollback()
        raw.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute(
                "INSERT INTO academic_import_record (batch_id, payload_json, row_ref, record_key) "
                "VALUES (11, '{}', 'dup', 's|[\"2026-2027-1\",\"课程\",1,1,\"1\"]')"
            )
        raw.rollback()
        raw.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute(
                "INSERT INTO course_meeting (user_id, term, course_name, weekday, section_start, "
                "section_end, weeks_csv, created_at, updated_at) VALUES (999, 'T5', '课程', 1, 1, "
                "2, '1', '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
            )
        raw.rollback()

        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute(
            "INSERT INTO academic_import_batch (id, user_id, kind, source_profile, source_format, "
            "term, scope, status, preview_hash, adapter_version, base_revision, result_revision, "
            "identity_status, created_at, expires_at) VALUES (12, 7, 'schedule', 'p1_template', "
            "'json', '2026-2027-1', 'partial', 'previewed', 'hash2', 'p1-v1', 0, NULL, "
            "'user_attested', '2026-01-01 00:00:00', '2026-01-01 00:30:00')"
        )
        raw.execute(
            "UPDATE academic_import_batch SET status='committed', result_revision=1 WHERE id=11"
        )
        raw.commit()

    # 部分唯一索引只约束 committed：同一 scope 的第二条 committed 必须被拒绝。
    with pytest.raises(sqlite3.IntegrityError):
        with closing(sqlite3.connect(path)) as raw:
            raw.execute("PRAGMA foreign_keys=ON")
            raw.execute(
                "INSERT INTO academic_import_batch (id, user_id, kind, source_profile, "
                "source_format, term, scope, status, preview_hash, adapter_version, "
                "base_revision, result_revision, identity_status, created_at, expires_at) "
                "VALUES (13, 7, 'schedule', 'p1_template', 'json', '2026-2027-1', 'partial', "
                "'committed', 'hash3', 'p1-v1', 1, 2, 'user_attested', "
                "'2026-01-01 00:00:00', '2026-01-01 00:30:00')"
            )

    with closing(sqlite3.connect(path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute("DELETE FROM academic_import_batch WHERE id=11")
        raw.commit()
        assert raw.execute("SELECT COUNT(*) FROM academic_import_record WHERE batch_id=11").fetchone()[0] == 0
        assert raw.execute(
            "SELECT source_batch_id FROM course_meeting WHERE id=31"
        ).fetchone()[0] is None
        assert raw.execute(
            "SELECT source_batch_id FROM grade_attempt WHERE id=41"
        ).fetchone()[0] is None
        assert raw.execute(
            "SELECT batch_id FROM academic_import_audit WHERE id=51"
        ).fetchone()[0] is None
        raw.execute("DELETE FROM user WHERE id=7")
        raw.commit()
        for table in ("course_meeting", "grade_attempt", "academic_import_audit",
                      "academic_import_batch", "academic_import_record"):
            assert raw.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] == 0


# ---------------------------------------------------------------------------
# c5：九项不变性基线 9/9
# ---------------------------------------------------------------------------
def test_c5_nine_frozen_baselines_match() -> None:
    actual = {
        relative: hashlib.sha256((PROJECT_ROOT / relative).read_bytes()).hexdigest()
        for relative in NINE_BASELINES
    }
    assert actual == NINE_BASELINES
