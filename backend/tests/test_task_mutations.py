"""B05-01 冻结验收：任务范围查询、计划开始时刻与计划删除（c1–c3）。

唯一依据：``docs/superpowers/plans/2026-11-17-B05-01任务范围时间字段与计划删除冻结.md``。
所有业务数据只写 conftest 的进程私有临时库；迁移用例使用本测试 ``tmp_path``
下的合成 SQLite 文件。每条删除断言都做六类行快照（plan / task / task_event /
focus_session / focus_interval / mutation_record）。不读真实库/.env/学校/网络。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select

from app.auth.service import hash_password
from app.core.clock import clock
from app.core.db import SessionLocal
from app.db.models import (
    FocusInterval,
    FocusSession,
    MutationRecord,
    StudyPlan,
    StudyTask,
    TaskEvent,
    User,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = BACKEND_DIR / "migrations"
API = "/api/v1"
BROWSER = "http://127.0.0.1:8000"
PASSWORD = "b05-task-mutations-password-2026"

BASELINE = "0001_baseline"
MID = "0002_transaction_foundation"
REV_0003 = "0003_task_planned_start_time"
HEAD = "0015_remove_community"
HEAD_TABLES = 45
FROZEN_0001_SHA256 = "3d2edd94d5e0ed36048f1f3ad71e24a6ad21eb591bf4a8df9f81f5f2229b17dc"
FROZEN_0002_SHA256 = "92460217dfa448728b0d5bc9912b7cd79fded3277be25b98d25460262b38c476"

SIX_TABLES = (
    "study_plan",
    "study_task",
    "task_event",
    "focus_session",
    "focus_interval",
    "mutation_record",
)


# ---------------------------------------------------------------------------
# 合成账号 / 登录 / seed
# ---------------------------------------------------------------------------
def _make_user(db, username: str) -> User:
    user = User(
        username=username,
        password_hash=hash_password(PASSWORD),
        role="student",
        display_name=username,
        department="人工智能学院",
        grade="2023级",
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(user)
    db.commit()
    return user


def _login(client, username: str) -> dict[str, str]:
    from tests.owner_support import login_headers
    return login_headers(client, username)


def _seed_plan(db, user_id: int, *, status: str = "active", version: int = 1, title: str = "B05 计划") -> StudyPlan:
    plan = StudyPlan(
        owner_id=user_id,
        title=title,
        goal="",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 12, 31),
        daily_minutes=60,
        status=status,
        version=version,
    )
    db.add(plan)
    db.flush()
    return plan


def _seed_task(
    db,
    user_id: int,
    *,
    plan_id: int | None = None,
    title: str = "B05 任务",
    scheduled_date: date | None = None,
    status: str = "todo",
    version: int = 1,
    planned_start_time: time | None = None,
    priority: str = "normal",
) -> StudyTask:
    task = StudyTask(
        owner_id=user_id,
        plan_id=plan_id,
        title=title,
        scheduled_date=scheduled_date or date(2026, 6, 15),
        planned_start_time=planned_start_time,
        estimated_minutes=25,
        priority=priority,
        status=status,
        version=version,
    )
    db.add(task)
    db.flush()
    return task


def _fresh():
    return SessionLocal()


def _rows(db, model, *order_by):
    stmt = select(model)
    for column in order_by:
        stmt = stmt.order_by(column)
    return db.scalars(stmt).all()


def _snapshot(db_path: Path) -> dict[str, list[tuple]]:
    """六类行快照：整表 SELECT *，按 rowid 稳定排序。"""
    with closing(sqlite3.connect(db_path)) as raw:
        return {
            table: [tuple(row) for row in raw.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]
            for table in SIX_TABLES
        }


def _alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return config


def _engine(path: Path):
    return sa.create_engine(f"sqlite:///{path.as_posix()}", future=True)


def _upgrade_to(db_path: Path, revision: str) -> None:
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            config = _alembic_config()
            config.attributes["connection"] = connection
            with connection.begin():
                command.upgrade(config, revision)
    finally:
        engine.dispose()


def _pragma_integrity(db_path: Path) -> None:
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []
        assert raw.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def _norm_sql(text: str) -> str:
    return " ".join(text.split())


def _delete_plan(client, plan_id: int, body, headers: dict[str, str]):
    """DELETE 带 JSON body（旧 starlette TestClient.delete 不接受 json=）。"""
    kwargs = {"headers": headers}
    if body is not None:
        kwargs["json"] = body
    return client.request("DELETE", f"{API}/plans/{plan_id}", **kwargs)


# ---------------------------------------------------------------------------
# c1 迁移：纯加列 + 已有 0002 数据升级
# ---------------------------------------------------------------------------
def test_c1_0003_is_pure_add_column_upgrading_existing_0002_data(tmp_path: Path) -> None:
    db_path = tmp_path / "existing_0002.db"
    _upgrade_to(db_path, MID)

    old_task_columns = [
        "id", "owner_id", "plan_id", "title", "scheduled_date", "estimated_minutes",
        "priority", "status", "completed_at", "version", "created_at", "updated_at",
    ]
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute(
            "INSERT INTO user (id, username, password_hash, role, display_name, department, grade, "
            "status, created_at) VALUES (7, 'b05_migrate', 'synthetic-hash', 'student', '旧库用户', "
            "'计算机', '2022', 'active', '2026-01-02 03:04:05')"
        )
        raw.execute(
            "INSERT INTO study_plan (id, owner_id, title, goal, start_date, end_date, daily_minutes, "
            "status, version, created_at, updated_at) VALUES (11, 7, '旧计划', '目标', '2026-01-01', "
            "'2026-03-01', 45, 'active', 4, '2026-01-02 03:04:05', '2026-01-03 00:00:00')"
        )
        raw.execute(
            "INSERT INTO study_task (id, owner_id, plan_id, title, scheduled_date, estimated_minutes, "
            "priority, status, completed_at, version, created_at, updated_at) VALUES (21, 7, 11, "
            "'旧任务', '2026-02-01', 30, 'high', 'done', '2026-02-01 10:00:00', 3, "
            "'2026-01-02 03:04:05', '2026-02-01 10:00:00')"
        )
        raw.commit()
        before_table_info = {
            row[1]: row for row in raw.execute("PRAGMA table_info(study_task)").fetchall()
        }
        before_task_rows = raw.execute(
            f"SELECT {', '.join(old_task_columns)} FROM study_task ORDER BY id"
        ).fetchall()
        before_ddl = {
            name: sql
            for name, sql in raw.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT IN ('study_task', 'alembic_version')"
            )
        }
        before_task_ddl = raw.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='study_task'"
        ).fetchone()[0]

    # 本用例的定点是 0003 纯加列，不是当前 head。显式升级到 REV_0003，
    # 0004 全链启动/升级覆盖由 test_academic_migrations.py 独立承担。
    _upgrade_to(db_path, REV_0003)

    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        after_table_info = {
            row[1]: row for row in raw.execute("PRAGMA table_info(study_task)").fetchall()
        }
        # 原列逐字段（名称/类型/非空/默认值/主键）不变，只多一列。
        assert set(after_table_info) == set(before_table_info) | {"planned_start_time"}
        for name, row in before_table_info.items():
            assert after_table_info[name] == row, name
        assert after_table_info["planned_start_time"][2] == "TIME"
        assert after_table_info["planned_start_time"][3] == 0  # notnull=0
        assert after_table_info["planned_start_time"][4] is None  # 无默认值
        assert after_table_info["planned_start_time"][5] == 0

        # 既有行其他列逐字段不变，新列为 NULL。
        assert raw.execute(f"SELECT {', '.join(old_task_columns)} FROM study_task ORDER BY id").fetchall() == before_task_rows
        assert raw.execute("SELECT planned_start_time FROM study_task").fetchall() == [(None,)]

        # 表 DDL：0003 之前已存在的表逐字节不变（study_task 仅追加可空列）；
        # 0003 不新增任何表。
        after_ddl = {
            name: sql
            for name, sql in raw.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT IN ('study_task', 'alembic_version')"
            )
        }
        assert after_ddl == before_ddl
        after_task_ddl = raw.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='study_task'"
        ).fetchone()[0]
        assert "planned_start_time" in after_task_ddl
        stripped = re.sub(r'\s*,\s*"?planned_start_time"?\s+TIME\b', "", after_task_ddl)
        assert _norm_sql(stripped) == _norm_sql(before_task_ddl)

        business_tables = [
            name
            for (name,) in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if not name.startswith("sqlite_") and name != "alembic_version"
        ]
        assert len(business_tables) == 26
        assert raw.execute("SELECT version_num FROM alembic_version").fetchall() == [(REV_0003,)]
    _pragma_integrity(db_path)

    # 0003 源码只做 add_column，不使用 batch 重建。
    source = (MIGRATIONS_DIR / "versions" / "0003_task_planned_start_time.py").read_text(encoding="utf-8")
    assert "op.add_column" in source
    assert "batch_alter_table" not in source
    assert "op.create_table" not in source
    assert "op.drop_table" not in source


def test_c1_frozen_revisions_and_head_are_expected() -> None:
    from alembic.script import ScriptDirectory

    from app.core.migrations import HEAD_REVISION, MID_REVISION, REV_0003 as CORE_0003, REV_0004, REV_0005, REV_0006, REV_0007, REV_0008

    assert hashlib.sha256((MIGRATIONS_DIR / "versions" / "0001_baseline.py").read_bytes()).hexdigest() == FROZEN_0001_SHA256
    assert hashlib.sha256((MIGRATIONS_DIR / "versions" / "0002_transaction_foundation.py").read_bytes()).hexdigest() == FROZEN_0002_SHA256
    assert HEAD_REVISION == HEAD
    assert MID_REVISION == MID
    assert CORE_0003 == REV_0003
    script = ScriptDirectory.from_config(_alembic_config())
    assert script.get_heads() == [HEAD]
    assert script.get_revision(HEAD).down_revision == "0014_m4b_community"
    assert script.get_revision(REV_0003).down_revision == MID
    assert script.get_revision(MID).down_revision == BASELINE


def test_c1_empty_database_runs_full_chain_to_head(tmp_path: Path) -> None:
    from app.core.migrations import HEAD_REVISION, ensure_current

    db_path = tmp_path / "empty.db"
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            result = ensure_current(connection)
    finally:
        engine.dispose()

    assert result.action == "created"
    assert result.revision == HEAD_REVISION == HEAD
    assert result.tables == HEAD_TABLES

    with closing(sqlite3.connect(db_path)) as raw:
        assert raw.execute("SELECT version_num FROM alembic_version").fetchall() == [(HEAD,)]
        columns = {row[1]: row for row in raw.execute("PRAGMA table_info(study_task)").fetchall()}
        assert columns["planned_start_time"][2].upper() == "TIME"
        assert columns["planned_start_time"][3] == 0
        assert columns["planned_start_time"][4] is None
        assert columns["planned_start_time"][5] == 0
        tables = {
            row[0]
            for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {
            "academic_import_batch",
            "academic_import_record",
            "course_meeting",
            "grade_attempt",
            "academic_import_audit",
        } <= tables
    _pragma_integrity(db_path)


def test_c1_unknown_revision_and_drift_rejected_without_writes(tmp_path: Path) -> None:
    from app.core.migrations import (
        SchemaMismatchError,
        UnsupportedRevisionError,
        ensure_current,
    )

    # 未知 revision：零写入拒绝。
    unknown_path = tmp_path / "unknown_revision.db"
    _upgrade_to(unknown_path, MID)
    with closing(sqlite3.connect(unknown_path)) as raw:
        raw.execute(
            "INSERT INTO user (id, username, password_hash, role, display_name, department, grade, "
            "status, created_at) VALUES (7, 'b05_unknown', 'synthetic-hash', 'student', '旧库用户', "
            "'计算机', '2022', 'active', '2026-01-02 03:04:05')"
        )
        raw.execute(
            "INSERT INTO study_task (id, owner_id, plan_id, title, scheduled_date, estimated_minutes, "
            "priority, status, completed_at, version, created_at, updated_at) VALUES (21, 7, NULL, "
            "'旧任务', '2026-02-01', 30, 'high', 'done', '2026-02-01 10:00:00', 3, "
            "'2026-01-02 03:04:05', '2026-02-01 10:00:00')"
        )
        raw.execute("UPDATE alembic_version SET version_num='9999_unknown'")
        raw.commit()
        before_schema = raw.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()
        before_rows = raw.execute("SELECT id, title, version FROM study_task ORDER BY id").fetchall()
    engine = _engine(unknown_path)
    try:
        with engine.connect() as connection:
            with pytest.raises(UnsupportedRevisionError):
                ensure_current(connection)
    finally:
        engine.dispose()
    with closing(sqlite3.connect(unknown_path)) as raw:
        assert raw.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall() == before_schema
        assert raw.execute("SELECT id, title, version FROM study_task ORDER BY id").fetchall() == before_rows
        assert raw.execute("SELECT version_num FROM alembic_version").fetchall() == [("9999_unknown",)]

    # 已知 0002 上的结构漂移：零写入拒绝，不升级、不修补。
    drift_path = tmp_path / "drift.db"
    _upgrade_to(drift_path, MID)
    with closing(sqlite3.connect(drift_path)) as raw:
        raw.execute("ALTER TABLE study_task ADD COLUMN stray_column TEXT")
        raw.commit()
        before_schema = raw.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()
    engine = _engine(drift_path)
    try:
        with engine.connect() as connection:
            with pytest.raises(SchemaMismatchError) as caught:
                ensure_current(connection)
    finally:
        engine.dispose()
    assert any("stray_column" in item for item in caught.value.differences)
    with closing(sqlite3.connect(drift_path)) as raw:
        assert raw.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall() == before_schema
        assert raw.execute("SELECT version_num FROM alembic_version").fetchall() == [(MID,)]
        columns = {row[1] for row in raw.execute("PRAGMA table_info(study_task)").fetchall()}
        assert "stray_column" in columns
        assert "planned_start_time" not in columns


# ---------------------------------------------------------------------------
# c2 planned_start_time
# ---------------------------------------------------------------------------
def test_c2_post_accepts_hh_mm_and_hh_mm_ss(client, db_session, b01_db_path: Path) -> None:
    user = _make_user(db_session, "c2-post-ok")
    headers = _login(client, user.username)

    first = client.post(
        f"{API}/tasks",
        json={"title": "上午任务", "scheduled_date": "2026-06-15", "planned_start_time": "09:30"},
        headers=headers,
    )
    assert first.status_code == 200, first.text
    assert first.json()["planned_start_time"] == "09:30:00"

    second = client.post(
        f"{API}/tasks",
        json={"title": "深夜任务", "scheduled_date": "2026-06-15", "planned_start_time": "23:59:59"},
        headers=headers,
    )
    assert second.status_code == 200, second.text
    assert second.json()["planned_start_time"] == "23:59:59"

    verify = _fresh()
    try:
        rows = [(t.title, t.planned_start_time) for t in _rows(verify, StudyTask, StudyTask.id)]
    finally:
        verify.close()
    assert rows == [("上午任务", time(9, 30)), ("深夜任务", time(23, 59, 59))]
    assert len(_snapshot(b01_db_path)["study_task"]) == 2


@pytest.mark.parametrize("value", ["24:00", "25:90", "12:60", "abc", "", "2月30日"])
def test_c2_post_rejects_invalid_time_without_residue(client, db_session, b01_db_path: Path, value: str) -> None:
    user = _make_user(db_session, f"c2-post-bad-{abs(hash(value)) % 100000}")
    headers = _login(client, user.username)
    before = _snapshot(b01_db_path)

    response = client.post(
        f"{API}/tasks",
        json={"title": "非法时间", "scheduled_date": "2026-06-15", "planned_start_time": value},
        headers=headers,
    )
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert _snapshot(b01_db_path) == before

    verify = _fresh()
    try:
        assert verify.scalar(select(func.count()).select_from(StudyTask).where(StudyTask.owner_id == user.id)) == 0
    finally:
        verify.close()


@pytest.mark.parametrize("value", ["24:00", "25:90", "12:60", "abc", "", "2月30日"])
def test_c2_patch_rejects_invalid_time_without_change(client, db_session, b01_db_path: Path, value: str) -> None:
    user = _make_user(db_session, f"c2-patch-bad-{abs(hash(value)) % 100000}")
    headers = _login(client, user.username)
    task = _seed_task(db_session, user.id, title="保持原样", planned_start_time=time(10, 0))
    db_session.commit()
    before = _snapshot(b01_db_path)

    response = client.patch(
        f"{API}/tasks/{task.id}",
        json={"expected_version": 1, "planned_start_time": value},
        headers=headers,
    )
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert _snapshot(b01_db_path) == before

    verify = _fresh()
    try:
        fresh = verify.get(StudyTask, task.id)
        assert fresh is not None
        assert fresh.version == 1
        assert fresh.planned_start_time == time(10, 0)
    finally:
        verify.close()


def test_c2_patch_accepts_time(client, db_session) -> None:
    user = _make_user(db_session, "c2-patch-ok")
    headers = _login(client, user.username)
    task = _seed_task(db_session, user.id)
    db_session.commit()

    response = client.patch(
        f"{API}/tasks/{task.id}",
        json={"expected_version": 1, "planned_start_time": "09:30"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["planned_start_time"] == "09:30:00"
    assert body["version"] == 2


def test_c2_patch_missing_field_keeps_and_null_clears(client, db_session) -> None:
    user = _make_user(db_session, "c2-missing-vs-null")
    headers = _login(client, user.username)
    task = _seed_task(db_session, user.id, planned_start_time=time(9, 30))
    db_session.commit()

    # 请求 1：不传 planned_start_time → 不改，但其他字段变更仍正常。
    first = client.patch(
        f"{API}/tasks/{task.id}",
        json={"expected_version": 1, "title": "改名但保留时刻"},
        headers=headers,
    )
    assert first.status_code == 200, first.text
    assert first.json()["planned_start_time"] == "09:30:00"
    assert first.json()["version"] == 2

    # 请求 2：显式传 null → 清空。
    second = client.patch(
        f"{API}/tasks/{task.id}",
        json={"expected_version": 2, "planned_start_time": None},
        headers=headers,
    )
    assert second.status_code == 200, second.text
    assert second.json()["planned_start_time"] is None
    assert second.json()["version"] == 3

    verify = _fresh()
    try:
        fresh = verify.get(StudyTask, task.id)
        assert fresh is not None
        assert fresh.title == "改名但保留时刻"
        assert fresh.planned_start_time is None
    finally:
        verify.close()


# ---------------------------------------------------------------------------
# c3 范围查询
# ---------------------------------------------------------------------------
def _seed_range_tasks(db, user_id: int) -> dict[str, int]:
    tasks = {
        "before": _seed_task(db, user_id, title="区间前", scheduled_date=date(2026, 5, 31)),
        "start": _seed_task(db, user_id, title="起点", scheduled_date=date(2026, 6, 1)),
        "end": _seed_task(db, user_id, title="终点", scheduled_date=date(2026, 6, 30)),
        "after": _seed_task(db, user_id, title="区间后", scheduled_date=date(2026, 7, 1)),
    }
    db.commit()
    return {name: task.id for name, task in tasks.items()}


def test_c3_range_includes_both_boundaries(client, db_session) -> None:
    user = _make_user(db_session, "c3-range-inclusive")
    headers = _login(client, user.username)
    ids = _seed_range_tasks(db_session, user.id)

    response = client.get(
        f"{API}/tasks", params={"start": "2026-06-01", "end": "2026-06-30"}, headers=headers
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["id"] for item in items] == [ids["start"], ids["end"]]
    assert [item["scheduled_date"] for item in items] == ["2026-06-01", "2026-06-30"]


def test_c3_range_start_after_end_returns_400(client, db_session) -> None:
    user = _make_user(db_session, "c3-range-reversed")
    headers = _login(client, user.username)
    _seed_range_tasks(db_session, user.id)

    response = client.get(
        f"{API}/tasks", params={"start": "2026-07-01", "end": "2026-06-01"}, headers=headers
    )
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_c3_range_span_over_366_returns_400_without_truncation(client, db_session) -> None:
    user = _make_user(db_session, "c3-range-span")
    headers = _login(client, user.username)
    ids = _seed_range_tasks(db_session, user.id)

    # 恰好 366 天（含两端 367 个自然日）允许。
    allowed = client.get(
        f"{API}/tasks", params={"start": "2026-01-01", "end": "2027-01-02"}, headers=headers
    )
    assert allowed.status_code == 200, allowed.text
    assert {item["id"] for item in allowed.json()["items"]} == set(ids.values())

    # 367 天差值 → 400，不静默截断。
    rejected = client.get(
        f"{API}/tasks", params={"start": "2026-01-01", "end": "2027-01-03"}, headers=headers
    )
    assert rejected.status_code == 400, rejected.text
    assert rejected.json()["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("start,end", [("abc", "2026-06-01"), ("2026-06-01", "2026-13-01"), ("2026-02-30", "2026-03-01")])
def test_c3_range_invalid_date_returns_400(client, db_session, start: str, end: str) -> None:
    user = _make_user(db_session, f"c3-range-bad-{abs(hash((start, end))) % 100000}")
    headers = _login(client, user.username)

    response = client.get(f"{API}/tasks", params={"start": start, "end": end}, headers=headers)
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"


# B05-01 整改：Python 3.11+ 的 date.fromisoformat 额外接受紧凑日期与 ISO 周日期，
# 必须在词法层拦回冻结接口的 YYYY-MM-DD 约定（7 类格式 × start/end 两个位置）。
INVALID_QUERY_DATE_FORMATS = (
    ("compact", "20260601"),
    ("iso-week", "2026-W23-1"),
    ("calendar-invalid", "2026-02-30"),
    ("datetime", "2026-06-01T00:00:00"),
    ("empty", ""),
    ("leading-space", " 2026-06-01"),
    ("non-padded", "2026-6-1"),
)


@pytest.mark.parametrize("field", ["start", "end"])
@pytest.mark.parametrize(
    "case,value",
    INVALID_QUERY_DATE_FORMATS,
    ids=[case for case, _ in INVALID_QUERY_DATE_FORMATS],
)
def test_c3_range_rejects_non_yyyy_mm_dd_formats_without_residue(
    client, db_session, b01_db_path: Path, case: str, value: str, field: str
) -> None:
    user = _make_user(db_session, f"c3-range-lex-{case}-{field}")
    headers = _login(client, user.username)
    _seed_range_tasks(db_session, user.id)
    params = {"start": "2026-06-01", "end": "2026-06-30"}
    params[field] = value

    before = _snapshot(b01_db_path)
    response = client.get(f"{API}/tasks", params=params, headers=headers)
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert _snapshot(b01_db_path) == before


def test_c3_range_valid_yyyy_mm_dd_boundaries_still_200(client, db_session) -> None:
    """词法门禁不改变合法格式与 end-1/end/end+1 的闭区间语义。"""
    user = _make_user(db_session, "c3-range-lex-boundary")
    headers = _login(client, user.username)
    ids = _seed_range_tasks(db_session, user.id)

    single_day = client.get(
        f"{API}/tasks", params={"start": "2026-06-01", "end": "2026-06-01"}, headers=headers
    )
    assert single_day.status_code == 200, single_day.text
    assert [item["id"] for item in single_day.json()["items"]] == [ids["start"]]

    cases = (
        ("end-1", "2026-06-01", "2026-06-29", [ids["start"]]),
        ("end", "2026-06-01", "2026-06-30", [ids["start"], ids["end"]]),
        ("end+1", "2026-06-01", "2026-07-01", [ids["start"], ids["end"], ids["after"]]),
    )
    for label, start, end, expected in cases:
        response = client.get(f"{API}/tasks", params={"start": start, "end": end}, headers=headers)
        assert response.status_code == 200, f"{label}: {response.text}"
        assert [item["id"] for item in response.json()["items"]] == expected, label


def test_c3_partial_range_falls_back_to_existing_behavior(client, db_session) -> None:
    user = _make_user(db_session, "c3-range-partial")
    headers = _login(client, user.username)
    ids = _seed_range_tasks(db_session, user.id)
    archived = _seed_task(db_session, user.id, title="归档任务", status="archived")
    db_session.commit()

    # 任一为空 → 不按区间筛选，回到「未带 start/end」的既有行为。
    response = client.get(f"{API}/tasks", params={"start": "2026-06-01"}, headers=headers)
    assert response.status_code == 200, response.text
    assert {item["id"] for item in response.json()["items"]} == set(ids.values())

    with_archived = client.get(
        f"{API}/tasks", params={"start": "2026-06-01", "include_archived": "true"}, headers=headers
    )
    assert {item["id"] for item in with_archived.json()["items"]} == set(ids.values()) | {archived.id}


def test_c3_no_params_matches_existing_behavior(client, db_session) -> None:
    user = _make_user(db_session, "c3-no-params")
    headers = _login(client, user.username)
    plan = _seed_plan(db_session, user.id, title="旧行为计划")
    low = _seed_task(
        db_session, user.id, plan_id=plan.id, title="低", scheduled_date=date(2026, 6, 15),
        priority="low", planned_start_time=time(8, 0),
    )
    high = _seed_task(
        db_session, user.id, plan_id=plan.id, title="高", scheduled_date=date(2026, 6, 15), priority="high"
    )
    later = _seed_task(db_session, user.id, title="第二天", scheduled_date=date(2026, 6, 16))
    archived = _seed_task(db_session, user.id, title="归档", status="archived")
    db_session.commit()

    response = client.get(f"{API}/tasks", headers=headers)
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    # 排序不变：scheduled_date, priority DESC（SQLite 文本降序：low 在 high 前）, id。
    assert [item["id"] for item in items] == [low.id, high.id, later.id]
    by_id = {item["id"]: item for item in items}
    assert by_id[low.id] == {
        "id": low.id,
        "plan_id": plan.id,
        "plan_title": "旧行为计划",
        "title": "低",
        "scheduled_date": "2026-06-15",
        "planned_start_time": "08:00:00",
        "estimated_minutes": 25,
        "priority": "low",
        "status": "todo",
        "kind": "task",
        "due_at": None,
        "version": 1,
        "completed_at": None,
        "is_overdue": True,
    }
    assert by_id[high.id]["plan_title"] == "旧行为计划"
    assert by_id[later.id]["planned_start_time"] is None
    assert archived.id not in by_id

    # 原有 date 过滤仍只取单日，逐字段一致。
    single = client.get(f"{API}/tasks", params={"date": "2026-06-15"}, headers=headers)
    assert [item["id"] for item in single.json()["items"]] == [low.id, high.id]

    with_archived = client.get(f"{API}/tasks", params={"include_archived": "true"}, headers=headers)
    assert {item["id"] for item in with_archived.json()["items"]} == {high.id, low.id, later.id, archived.id}


# ---------------------------------------------------------------------------
# c3 计划删除
# ---------------------------------------------------------------------------
def test_c3_delete_plan_unbinds_tasks_and_preserves_history(client, db_session, b01_db_path: Path) -> None:
    user = _make_user(db_session, "c3-delete-preserve")
    headers = _login(client, user.username)
    plan = _seed_plan(db_session, user.id, version=1)
    done = _seed_task(db_session, user.id, plan_id=plan.id, title="已完成任务", planned_start_time=time(9, 30))
    todo = _seed_task(db_session, user.id, plan_id=plan.id, title="待办任务", scheduled_date=date(2026, 6, 16))
    other = _seed_task(db_session, user.id, title="无关任务", scheduled_date=date(2026, 6, 17))
    db_session.commit()

    completed = client.post(
        f"{API}/tasks/{done.id}/complete",
        json={"expected_version": 1},
        headers=headers,
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["created_event"] is True

    session = FocusSession(
        owner_id=user.id,
        task_id=done.id,
        status="completed",
        target_minutes=25,
        started_at=datetime(2026, 6, 15, 1, 0, 0),
        ended_at=datetime(2026, 6, 15, 1, 25, 0),
        last_resumed_at=None,
        accumulated_seconds=1500,
        version=2,
        client_key=None,
    )
    db_session.add(session)
    db_session.flush()
    interval = FocusInterval(
        session_id=session.id,
        owner_id=user.id,
        start_at=datetime(2026, 6, 15, 1, 0, 0),
        end_at=datetime(2026, 6, 15, 1, 25, 0),
    )
    db_session.add(interval)
    db_session.commit()

    before = _snapshot(b01_db_path)
    assert len(before["task_event"]) == 1
    assert len(before["focus_session"]) == 1
    assert len(before["focus_interval"]) == 1
    before_tasks = {row[0]: row for row in before["study_task"]}

    response = _delete_plan(
        client, plan.id, {"expected_version": 1},
        {**headers, "X-Idempotency-Key": "c3-delete-preserve-key"},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"plan_id": plan.id, "deleted": True, "unbound_tasks": 2}

    after = _snapshot(b01_db_path)
    assert after["study_plan"] == []
    # 历史事实行完全保留（不是空表断言：删除前确实有 completed 事件与专注区间）。
    assert after["task_event"] == before["task_event"]
    assert after["focus_session"] == before["focus_session"]
    assert after["focus_interval"] == before["focus_interval"]

    verify = _fresh()
    try:
        done_row = verify.get(StudyTask, done.id)
        todo_row = verify.get(StudyTask, todo.id)
        other_row = verify.get(StudyTask, other.id)
        assert done_row is not None and todo_row is not None and other_row is not None
        # 解绑、版本 +1、状态与其余字段不变；不产生 TaskEvent。
        assert done_row.plan_id is None and todo_row.plan_id is None
        assert done_row.version == 3 and todo_row.version == 2
        assert done_row.status == "done" and todo_row.status == "todo"
        assert done_row.title == "已完成任务" and todo_row.title == "待办任务"
        assert done_row.planned_start_time == time(9, 30)
        assert other_row.plan_id is None
        assert other_row.version == 1
        assert verify.scalar(select(func.count()).select_from(TaskEvent)) == 1
        record = verify.get(MutationRecord, (user.id, "plan.delete", "c3-delete-preserve-key"))
        assert record is not None
        assert json.loads(record.resource_refs_json) == [f"plan:{plan.id}"]
        assert json.loads(record.result_json)["deleted"] is True
    finally:
        verify.close()

    # 六类行中只有计划消失、任务被解绑，mutation_record 记录首次结果。
    after_tasks = {row[0]: row for row in after["study_task"]}
    assert set(after_tasks) == set(before_tasks)
    assert len(after["mutation_record"]) == len(before["mutation_record"]) + 1


def test_c3_delete_plan_wrong_version_is_409_and_zero_change(client, db_session, b01_db_path: Path) -> None:
    user = _make_user(db_session, "c3-delete-conflict")
    headers = _login(client, user.username)
    plan = _seed_plan(db_session, user.id, version=2)
    _seed_task(db_session, user.id, plan_id=plan.id, title="不应解绑")
    db_session.commit()
    before = _snapshot(b01_db_path)

    response = _delete_plan(
        client, plan.id, {"expected_version": 1},
        {**headers, "X-Idempotency-Key": "c3-delete-conflict-key"},
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "VERSION_CONFLICT"
    # 任务解绑与幂等 claim 都随外层事务回滚。
    assert _snapshot(b01_db_path) == before


@pytest.mark.parametrize(
    "body,code",
    [
        (None, "VERSION_REQUIRED"),
        ({}, "VERSION_REQUIRED"),
        ({"expected_version": "1"}, "VALIDATION_ERROR"),
        ({"expected_version": True}, "VALIDATION_ERROR"),
        ({"expected_version": 1.5}, "VALIDATION_ERROR"),
    ],
)
def test_c3_delete_plan_missing_or_invalid_version_400(client, db_session, b01_db_path: Path, body, code: str) -> None:
    user = _make_user(db_session, f"c3-delete-version-{abs(hash((str(body), code))) % 100000}")
    headers = _login(client, user.username)
    plan = _seed_plan(db_session, user.id, version=1)
    _seed_task(db_session, user.id, plan_id=plan.id)
    db_session.commit()
    before = _snapshot(b01_db_path)

    response = _delete_plan(client, plan.id, body, headers)
    assert response.status_code == 400, response.text
    assert response.json()["code"] == code
    assert _snapshot(b01_db_path) == before


def test_c3_delete_plan_non_owner_404_same_as_missing(client, db_session, b01_db_path: Path) -> None:
    owner = _make_user(db_session, "c3-delete-owner")
    intruder = _make_user(db_session, "c3-delete-intruder")
    headers = _login(client, intruder.username)
    plan = _seed_plan(db_session, owner.id, version=1)
    _seed_task(db_session, owner.id, plan_id=plan.id)
    db_session.commit()
    before = _snapshot(b01_db_path)

    foreign = _delete_plan(client, plan.id, {"expected_version": 1}, headers)
    missing = _delete_plan(client, 999999, {"expected_version": 1}, headers)
    assert foreign.status_code == missing.status_code == 404, foreign.text
    assert foreign.json()["code"] == missing.json()["code"] == "NOT_FOUND"
    assert foreign.json()["message"] == missing.json()["message"]
    assert _snapshot(b01_db_path) == before


def test_c3_delete_archived_plan_allowed(client, db_session, b01_db_path: Path) -> None:
    user = _make_user(db_session, "c3-delete-archived")
    headers = _login(client, user.username)
    plan = _seed_plan(db_session, user.id, status="archived", version=4)
    task = _seed_task(db_session, user.id, plan_id=plan.id, title="归档计划任务")
    db_session.commit()
    before = _snapshot(b01_db_path)

    response = _delete_plan(client, plan.id, {"expected_version": 4}, headers)
    assert response.status_code == 200, response.text
    assert response.json()["unbound_tasks"] == 1

    after = _snapshot(b01_db_path)
    assert after["study_plan"] == []
    assert after["task_event"] == before["task_event"]
    assert after["focus_session"] == before["focus_session"]
    assert after["focus_interval"] == before["focus_interval"]
    assert after["mutation_record"] == before["mutation_record"]

    verify = _fresh()
    try:
        assert verify.get(StudyPlan, plan.id) is None
        fresh = verify.get(StudyTask, task.id)
        assert fresh is not None
        assert fresh.plan_id is None
        assert fresh.version == 2
        assert fresh.status == "todo"
    finally:
        verify.close()


def test_c3_delete_plan_replay_same_key_returns_same_result(client, db_session, b01_db_path: Path) -> None:
    user = _make_user(db_session, "c3-delete-replay")
    headers = _login(client, user.username)
    plan = _seed_plan(db_session, user.id, version=1)
    _seed_task(db_session, user.id, plan_id=plan.id)
    db_session.commit()

    request_headers = {**headers, "X-Idempotency-Key": "c3-delete-replay-key"}
    first = _delete_plan(client, plan.id, {"expected_version": 1}, request_headers)
    assert first.status_code == 200, first.text
    after_first = _snapshot(b01_db_path)

    second = _delete_plan(client, plan.id, {"expected_version": 1}, request_headers)
    assert second.status_code == 200, second.text
    assert second.json() == first.json()
    assert _snapshot(b01_db_path) == after_first

    conflict = _delete_plan(client, plan.id, {"expected_version": 2}, request_headers)
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "MUTATION_KEY_CONFLICT"
    assert _snapshot(b01_db_path) == after_first

    verify = _fresh()
    try:
        rows = verify.scalars(
            select(MutationRecord).where(MutationRecord.action == "plan.delete")
        ).all()
        assert len(rows) == 1
        assert json.loads(rows[0].resource_refs_json) == [f"plan:{plan.id}"]
    finally:
        verify.close()
