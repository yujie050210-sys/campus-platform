"""B04 专注及学习统计冻结验收（c1–c4）。

唯一依据：docs/superpowers/plans/2026-11-17-B04-专注及学习统计冻结.md。
全部数据只写本进程 B01 临时库；HTTP 走真实登录 + CSRF；双连接用独立
SessionLocal；假时钟用 FixedClock 注入；不访问学校/网络/真实模型/真实库。
本文件为新增，不删除、不 skip/xfail 任何旧负例。
"""
from __future__ import annotations

import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError

from tests.owner_support import Actor
from app.auth.service import hash_password
from app.core.clock import LOCAL_TZ, FixedClock, iso
from app.core.db import SessionLocal, engine
from app.core.errors import AppError
from app.db.models import (
    AuditLog,
    DailyCheckin,
    FocusInterval,
    FocusSession,
    MutationRecord,
    StudyTask,
    TaskEvent,
    User,
)
from app.study import checkins, focus, routes as study_routes, summary

BACKEND_DIR = Path(__file__).resolve().parents[1]
PASSWORD = "focus-statistics-password-2026"
API = "/api/v1"
BROWSER = "http://127.0.0.1:8000"
T0 = datetime(2026, 11, 17, 2, 0, 0, tzinfo=timezone.utc)  # Asia/Shanghai 10:00


# ---------------------------------------------------------------------------
# 合成账号 / 会话 / 计数 helper
# ---------------------------------------------------------------------------
def _make_user(db_session, username: str) -> User:
    user = User(
        username=username,
        password_hash=hash_password(PASSWORD),
        role="student",
        display_name=username,
        department="人工智能学院",
        grade="2023级",
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(user)
    db_session.commit()
    return user


def _actor(db_session, username: str) -> Actor:
    user = db_session.scalar(select(User).where(User.username == username))
    assert user is not None
    return Actor(
        user_id=user.id,
        role=user.role,
        session_id=0,
        status=user.status,
        username=user.username,
        display_name=user.display_name,
        department=user.department,
        grade=user.grade,
    )


def _login(client, username: str) -> dict[str, str]:
    from tests.owner_support import login_headers
    return login_headers(client, username)


def _fresh():
    return SessionLocal()


def _count(db, model, **filters) -> int:
    stmt = select(func.count()).select_from(model)
    for key, value in filters.items():
        stmt = stmt.where(getattr(model, key) == value)
    return db.scalar(stmt) or 0


def _fingerprint(db, user_id: int) -> dict[str, int]:
    """c2 的五类行零残留基线。"""
    return {
        "focus_session": _count(db, FocusSession, owner_id=user_id),
        "focus_interval": _count(db, FocusInterval, owner_id=user_id),
        "mutation_record": _count(db, MutationRecord, user_id=user_id),
        "task_event": _count(db, TaskEvent, owner_id=user_id),
        "audit_log": _count(db, AuditLog, actor_id=user_id),
    }


def _assert_fingerprint(db, user_id: int, expected: dict[str, int]) -> None:
    assert _fingerprint(db, user_id) == expected


def _fixed_clock(monkeypatch, moment: datetime = T0) -> FixedClock:
    fixed = FixedClock(moment)
    monkeypatch.setattr(focus, "clock", fixed)
    monkeypatch.setattr(checkins, "clock", fixed)
    monkeypatch.setattr(summary, "clock", fixed)
    return fixed


def _local_naive(day: date, hour: int = 0, minute: int = 0, second: int = 0) -> datetime:
    local = datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=LOCAL_TZ)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def _add_session(
    db,
    user_id: int,
    *,
    status: str,
    target_minutes: int,
    start_at: datetime,
    end_at: datetime | None,
    accumulated_seconds: int,
    version: int = 2,
) -> FocusSession:
    session = FocusSession(
        owner_id=user_id,
        status=status,
        target_minutes=target_minutes,
        started_at=start_at,
        ended_at=end_at,
        last_resumed_at=None,
        accumulated_seconds=accumulated_seconds,
        version=version,
        client_key=None,
    )
    db.add(session)
    db.flush()
    if end_at is not None:
        db.add(FocusInterval(session_id=session.id, owner_id=user_id, start_at=start_at, end_at=end_at))
    db.commit()
    return session


# ---------------------------------------------------------------------------
# c1 区间结算与封顶
# ---------------------------------------------------------------------------
def test_c1_run_pause_finish_exact_seconds(db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b04-c1-ledger")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)

    started = focus.start_focus(actor, db_session, 25, None, None)
    db_session.commit()
    assert started["status"] == "running"
    assert started["accumulated_seconds"] == 0
    assert started["version"] == 1

    fixed.advance(seconds=60)
    paused = focus.transition(actor, db_session, started["id"], "pause", 1)
    db_session.commit()
    assert paused["status"] == "paused"
    assert paused["accumulated_seconds"] == 60
    assert paused["version"] == 2

    fixed.advance(seconds=120)
    resumed = focus.transition(actor, db_session, started["id"], "resume", 2)
    db_session.commit()
    assert resumed["status"] == "running"
    assert resumed["accumulated_seconds"] == 60
    assert resumed["version"] == 3

    finished = focus.transition(actor, db_session, started["id"], "finish", 3)
    db_session.commit()
    assert finished["status"] == "cancelled"
    assert finished["accumulated_seconds"] == 60
    assert finished["remaining_seconds"] == 25 * 60 - 60
    assert finished["version"] == 4

    today = fixed.local_date()
    data = summary.study_summary(actor, db_session, today, today)
    assert data["totals"]["focus_seconds"] == 60
    assert sum(item["focus_seconds"] for item in data["days"]) == 60


def test_c1_cross_midnight_30_90(db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b04-c1-midnight")
    actor = _actor(db_session, user.username)
    # 2026-11-17 15:59:30 UTC = 2026-11-17 23:59:30 Asia/Shanghai
    fixed = _fixed_clock(monkeypatch, datetime(2026, 11, 17, 15, 59, 30, tzinfo=timezone.utc))

    started = focus.start_focus(actor, db_session, 25, None, None)
    db_session.commit()
    fixed.advance(seconds=120)  # 00:01:30 次日
    focus.transition(actor, db_session, started["id"], "finish", 1)
    db_session.commit()

    day1 = date(2026, 11, 17)
    day2 = date(2026, 11, 18)
    data = summary.study_summary(actor, db_session, day1, day2)
    by_day = {item["date"]: item["focus_seconds"] for item in data["days"]}
    assert by_day[day1.isoformat()] == 30
    assert by_day[day2.isoformat()] == 90
    assert data["totals"]["focus_seconds"] == 120
    assert data["totals"]["focus_seconds"] == sum(by_day.values())


def test_c1_cap_with_multiple_pause_resume(db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b04-c1-cap")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)

    started = focus.start_focus(actor, db_session, 25, None, None)
    db_session.commit()
    sid = started["id"]

    fixed.advance(minutes=20)
    first_pause = focus.transition(actor, db_session, sid, "pause", 1)
    db_session.commit()
    assert first_pause["accumulated_seconds"] == 1200

    fixed.advance(minutes=20)
    focus.transition(actor, db_session, sid, "resume", 2)
    db_session.commit()

    fixed.advance(minutes=20)
    second_pause = focus.transition(actor, db_session, sid, "pause", 3)
    db_session.commit()
    assert second_pause["accumulated_seconds"] == 1500

    fixed.advance(minutes=20)
    focus.transition(actor, db_session, sid, "resume", 4)
    db_session.commit()

    fixed.advance(minutes=20)
    finished = focus.transition(actor, db_session, sid, "finish", 5)
    db_session.commit()
    assert finished["status"] == "completed"
    assert finished["accumulated_seconds"] == 25 * 60
    assert finished["remaining_seconds"] == 0
    assert finished["version"] == 6

    today = fixed.local_date()
    data = summary.study_summary(actor, db_session, today, today)
    assert data["totals"]["focus_seconds"] == 25 * 60
    assert sum(item["focus_seconds"] for item in data["days"]) == 25 * 60


def test_c1_pause_at_start_then_finish_does_not_count_pause(db_session, monkeypatch) -> None:
    """零长度已关闭区间不能被误认为开放区间，否则暂停时长会算进专注。"""
    user = _make_user(db_session, "b04-c1-zero-segment")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)

    started = focus.start_focus(actor, db_session, 25, None, None)
    db_session.commit()
    sid = started["id"]

    paused = focus.transition(actor, db_session, sid, "pause", 1)
    db_session.commit()
    assert paused["status"] == "paused"
    assert paused["accumulated_seconds"] == 0

    fixed.advance(seconds=120)
    finished = focus.transition(actor, db_session, sid, "finish", 2)
    db_session.commit()
    assert finished["status"] == "cancelled"
    assert finished["accumulated_seconds"] == 0
    assert finished["version"] == 3

    today = fixed.local_date()
    data = summary.study_summary(actor, db_session, today, today)
    assert data["totals"]["focus_seconds"] == 0


def test_c1_split_intervals_local_boundaries() -> None:
    def local(y: int, m: int, d: int, hh: int, mm: int, ss: int) -> datetime:
        return datetime(y, m, d, hh, mm, ss, tzinfo=LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None)

    day = date(2026, 11, 17)
    next_day = date(2026, 11, 18)
    # 00:00:00 起点：整天归属当天
    assert summary.split_intervals_by_local_date([(local(2026, 11, 17, 0, 0, 0), local(2026, 11, 17, 0, 0, 59))]) == {
        day: 59
    }
    # 23:59:59 跨 0 点：1 秒 + 1 秒
    assert summary.split_intervals_by_local_date([(local(2026, 11, 17, 23, 59, 59), local(2026, 11, 18, 0, 0, 1))]) == {
        day: 1,
        next_day: 1,
    }
    # 冻结金样本：30 + 90
    assert summary.split_intervals_by_local_date([(local(2026, 11, 17, 23, 59, 30), local(2026, 11, 18, 0, 1, 30))]) == {
        day: 30,
        next_day: 90,
    }
    # 空/倒置区间不产出负数
    assert summary.split_intervals_by_local_date([(local(2026, 11, 17, 10, 0, 0), local(2026, 11, 17, 10, 0, 0))]) == {}


# ---------------------------------------------------------------------------
# c2 CAS 与状态机
# ---------------------------------------------------------------------------
def test_c2_http_three_actions_require_expected_version(client, db_session) -> None:
    user = _make_user(db_session, "b04-c2-version-required")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b04-c2-start-no-version"}
    started = client.post(
        f"{API}/focus/sessions", json={"duration_minutes": 25, "task_id": None}, headers=headers
    )
    assert started.status_code == 200, started.text
    sid = started.json()["id"]

    for action in ("pause", "resume", "finish"):
        response = client.post(f"{API}/focus/sessions/{sid}/transition", json={"action": action}, headers=headers)
        assert response.status_code == 400, (action, response.text)
        assert response.json()["code"] == "VERSION_REQUIRED"

    for bad in ("1", 1.5, True, [], {}):
        response = client.post(
            f"{API}/focus/sessions/{sid}/transition",
            json={"action": "pause", "expected_version": bad},
            headers=headers,
        )
        assert response.status_code == 400, (bad, response.text)
        assert response.json()["code"] == "VALIDATION_ERROR"

    verify = _fresh()
    try:
        persisted = verify.get(FocusSession, sid)
        assert persisted.status == "running"
        assert persisted.version == 1
        assert _count(verify, FocusInterval, session_id=sid) == 1
    finally:
        verify.close()


def test_c2_old_version_conflict_zero_writes(db_session) -> None:
    user = _make_user(db_session, "b04-c2-old-version")
    actor = _actor(db_session, user.username)
    started = focus.start_focus(actor, db_session, 25, None, None)
    db_session.commit()
    baseline = _fingerprint(db_session, user.id)

    with pytest.raises(AppError) as caught:
        focus.transition(actor, db_session, started["id"], "pause", 99)
    assert caught.value.code == "VERSION_CONFLICT"
    assert caught.value.status_code == 409
    db_session.rollback()

    _assert_fingerprint(db_session, user.id, baseline)
    persisted = db_session.get(FocusSession, started["id"])
    assert persisted.status == "running"
    assert persisted.version == 1


def test_c2_two_connections_stale_version_only_one_wins(db_session) -> None:
    user = _make_user(db_session, "b04-c2-two-conn")
    actor = _actor(db_session, user.username)
    started = focus.start_focus(actor, db_session, 25, None, None)
    db_session.commit()
    sid = started["id"]

    conn_b = _fresh()
    try:
        observed_b = conn_b.get(FocusSession, sid)
        assert observed_b.version == 1
        conn_b.rollback()  # 结束 B 的读事务，稍后用同一预期版本真正写入

        winner = focus.transition(actor, db_session, sid, "pause", 1)
        db_session.commit()
        assert winner["status"] == "paused"
        assert winner["version"] == 2

        with pytest.raises(AppError) as caught:
            focus.transition(actor, conn_b, sid, "pause", 1)
        assert caught.value.code == "VERSION_CONFLICT"
        assert caught.value.status_code == 409
        conn_b.rollback()
    finally:
        conn_b.close()

    verify = _fresh()
    try:
        persisted = verify.get(FocusSession, sid)
        assert persisted.status == "paused"
        assert persisted.version == 2
        assert _count(verify, FocusInterval, session_id=sid) == 1
    finally:
        verify.close()


def test_c2_repeat_finish_and_invalid_state(db_session) -> None:
    user = _make_user(db_session, "b04-c2-repeat-finish")
    actor = _actor(db_session, user.username)
    started = focus.start_focus(actor, db_session, 25, None, None)
    db_session.commit()
    sid = started["id"]

    first = focus.transition(actor, db_session, sid, "finish", 1)
    db_session.commit()
    assert first["status"] == "cancelled"
    assert first["version"] == 2
    interval_count = _count(db_session, FocusInterval, session_id=sid)

    second = focus.transition(actor, db_session, sid, "finish", 2)
    db_session.commit()
    for field in (
        "id",
        "status",
        "target_minutes",
        "accumulated_seconds",
        "remaining_seconds",
        "progress",
        "started_at",
        "ended_at",
        "version",
        "task",
    ):
        assert second[field] == first[field], field
    assert second["version"] == 2
    assert _count(db_session, FocusInterval, session_id=sid) == interval_count

    with pytest.raises(AppError) as old:
        focus.transition(actor, db_session, sid, "finish", 1)
    assert old.value.code == "VERSION_CONFLICT"
    db_session.rollback()

    with pytest.raises(AppError) as invalid_pause:
        focus.transition(actor, db_session, sid, "pause", 2)
    assert invalid_pause.value.code == "INVALID_STATE"
    db_session.rollback()

    new_session = focus.start_focus(actor, db_session, 25, None, None)
    db_session.commit()
    with pytest.raises(AppError) as invalid_resume:
        focus.transition(actor, db_session, new_session["id"], "resume", 1)
    assert invalid_resume.value.code == "INVALID_STATE"
    db_session.rollback()


def test_c2_http_repeat_finish_is_200_without_version_bump(client, db_session) -> None:
    user = _make_user(db_session, "b04-c2-http-repeat")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b04-c2-http-repeat-start"}
    started = client.post(
        f"{API}/focus/sessions", json={"duration_minutes": 25, "task_id": None}, headers=headers
    )
    assert started.status_code == 200, started.text
    sid = started.json()["id"]
    assert started.json()["version"] == 1

    first = client.post(
        f"{API}/focus/sessions/{sid}/transition",
        json={"action": "finish", "expected_version": 1},
        headers=headers,
    )
    assert first.status_code == 200, first.text
    assert first.json()["version"] == 2

    second = client.post(
        f"{API}/focus/sessions/{sid}/transition",
        json={"action": "finish", "expected_version": 2},
        headers=headers,
    )
    assert second.status_code == 200, second.text
    assert second.json()["version"] == 2
    assert second.json()["status"] == first.json()["status"]

    old_version = client.post(
        f"{API}/focus/sessions/{sid}/transition",
        json={"action": "finish", "expected_version": 1},
        headers=headers,
    )
    assert old_version.status_code == 409, old_version.text
    assert old_version.json()["code"] == "VERSION_CONFLICT"

    verify = _fresh()
    try:
        persisted = verify.get(FocusSession, sid)
        assert persisted.version == 2
        assert _count(verify, FocusInterval, session_id=sid) == 1
    finally:
        verify.close()


def test_c2_rejection_keeps_five_tables_unchanged(client, db_session) -> None:
    user = _make_user(db_session, "b04-c2-zero-residue")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b04-c2-residue-start"}
    started = client.post(
        f"{API}/focus/sessions", json={"duration_minutes": 25, "task_id": None}, headers=headers
    )
    assert started.status_code == 200, started.text
    sid = started.json()["id"]
    baseline = _fingerprint(db_session, user.id)

    old_version = client.post(
        f"{API}/focus/sessions/{sid}/transition",
        json={"action": "pause", "expected_version": 99},
        headers=headers,
    )
    assert old_version.status_code == 409
    assert old_version.json()["code"] == "VERSION_CONFLICT"

    invalid_state = client.post(
        f"{API}/focus/sessions/{sid}/transition",
        json={"action": "resume", "expected_version": 1},
        headers=headers,
    )
    assert invalid_state.status_code == 409
    assert invalid_state.json()["code"] == "INVALID_STATE"

    missing_version = client.post(
        f"{API}/focus/sessions/{sid}/transition",
        json={"action": "finish"},
        headers=headers,
    )
    assert missing_version.status_code == 400
    assert missing_version.json()["code"] == "VERSION_REQUIRED"

    verify = _fresh()
    try:
        _assert_fingerprint(verify, user.id, baseline)
        persisted = verify.get(FocusSession, sid)
        assert persisted.status == "running"
        assert persisted.version == 1
    finally:
        verify.close()


# ---------------------------------------------------------------------------
# c3 休眠/重启与幂等作用域
# ---------------------------------------------------------------------------
def test_c3_stale_truncation_no_inflation_and_idempotent(db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b04-c3-stale")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)

    started = focus.start_focus(actor, db_session, 60, None, None)
    db_session.commit()
    sid = started["id"]
    last_resumed = db_session.get(FocusSession, sid).last_resumed_at
    assert last_resumed is not None
    cutoff = last_resumed + timedelta(seconds=focus.FOCUS_STALE_SECONDS)

    fixed.advance(hours=3)
    view = focus.current_focus(actor, db_session)
    assert view is not None
    assert view["stale_truncated"] is True
    assert view["status"] == "completed"
    assert view["version"] == 2
    assert view["accumulated_seconds"] == 60 * 60  # 封顶，不是 3 小时
    db_session.commit()

    verify = _fresh()
    try:
        persisted = verify.get(FocusSession, sid)
        assert persisted.status == "completed"
        assert persisted.version == 2
        assert persisted.accumulated_seconds == 60 * 60
        assert persisted.last_resumed_at is None
        assert persisted.ended_at == cutoff
        interval = verify.scalar(select(FocusInterval).where(FocusInterval.session_id == sid))
        assert interval.end_at == cutoff
        assert interval.end_at == last_resumed + timedelta(seconds=focus.FOCUS_STALE_SECONDS)
    finally:
        verify.close()

    again = _fresh()
    try:
        assert focus.current_focus(actor, again) is None
        assert again.get(FocusSession, sid).version == 2
    finally:
        again.close()


def test_c3_stale_cancelled_when_below_cap(db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b04-c3-stale-cancel")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)
    started_at = T0.replace(tzinfo=None)
    session = FocusSession(
        owner_id=user.id,
        status="running",
        target_minutes=90,
        started_at=started_at,
        ended_at=None,
        last_resumed_at=started_at,
        accumulated_seconds=0,
        version=1,
        client_key=None,
    )
    db_session.add(session)
    db_session.flush()
    db_session.add(
        FocusInterval(session_id=session.id, owner_id=user.id, start_at=started_at, end_at=started_at)
    )
    db_session.commit()

    fixed.advance(minutes=90, seconds=1)
    view = focus.current_focus(actor, db_session)
    db_session.commit()
    assert view is not None
    assert view["stale_truncated"] is True
    assert view["status"] == "completed"
    assert view["accumulated_seconds"] == 90 * 60
    assert view["stale_minutes"] == 90


def test_c3_http_current_commits_stale_settlement_once(client, db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b04-c3-http-stale")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)
    started = focus.start_focus(actor, db_session, 25, None, None)
    db_session.commit()
    sid = started["id"]
    _login(client, user.username)

    fixed.advance(hours=3)
    first = client.get(f"{API}/focus/sessions/current")
    assert first.status_code == 200, first.text
    assert first.json() == {"session": None, "stale_truncated": True}

    verify = _fresh()
    try:
        persisted = verify.get(FocusSession, sid)
        assert persisted.status == "completed"
        assert persisted.version == 2
    finally:
        verify.close()

    second = client.get(f"{API}/focus/sessions/current")
    assert second.status_code == 200, second.text
    assert second.json() == {"session": None}

    verify = _fresh()
    try:
        assert verify.get(FocusSession, sid).version == 2
    finally:
        verify.close()


def test_f1_http_list_stale_settlement_persists_once(client, db_session, monkeypatch) -> None:
    """F1：列表读取触发的失联结算必须提交，第二次读取无 flag、库不变。"""
    user = _make_user(db_session, "b04-f1-list")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)
    started = focus.start_focus(actor, db_session, 60, None, None)
    db_session.commit()
    sid = started["id"]
    last_resumed = db_session.get(FocusSession, sid).last_resumed_at
    assert last_resumed is not None
    cutoff = last_resumed + timedelta(seconds=focus.FOCUS_STALE_SECONDS)
    _login(client, user.username)

    fixed.advance(hours=3)
    first = client.get(f"{API}/focus/sessions")
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["stale_truncated"] is True
    first_item = next(item for item in first_body["items"] if item["id"] == sid)
    assert first_item["status"] == "completed"
    assert first_item["version"] == 2
    assert first_item["accumulated_seconds"] == 60 * 60
    assert first_item["stale_truncated"] is True
    assert first_item["stale_minutes"] == 60
    assert first_item["ended_at"] == iso(cutoff)

    verify = _fresh()
    try:
        persisted = verify.get(FocusSession, sid)
        assert persisted.status == "completed"
        assert persisted.version == 2
        assert persisted.accumulated_seconds == 60 * 60
        assert persisted.last_resumed_at is None
        assert persisted.ended_at == cutoff
        interval = verify.scalar(select(FocusInterval).where(FocusInterval.session_id == sid))
        assert interval.end_at == cutoff
        assert interval.end_at == last_resumed + timedelta(seconds=focus.FOCUS_STALE_SECONDS)
    finally:
        verify.close()

    second = client.get(f"{API}/focus/sessions")
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert "stale_truncated" not in second_body
    second_item = next(item for item in second_body["items"] if item["id"] == sid)
    assert "stale_truncated" not in second_item
    assert second_item["version"] == 2
    assert second_item["accumulated_seconds"] == 60 * 60
    verify = _fresh()
    try:
        assert verify.get(FocusSession, sid).version == 2
        assert verify.get(FocusSession, sid).ended_at == cutoff
        assert _count(verify, FocusInterval, session_id=sid) == 1
    finally:
        verify.close()


def test_f1_http_today_stale_settlement_persists_and_exposes_flag(
    client, db_session, monkeypatch
) -> None:
    """F1：/today 也要提交失联结算，且不能吞掉 stale_truncated 标志。"""
    user = _make_user(db_session, "b04-f1-today")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)
    monkeypatch.setattr(study_routes, "clock", fixed)
    started = focus.start_focus(actor, db_session, 60, None, None)
    db_session.commit()
    sid = started["id"]
    last_resumed = db_session.get(FocusSession, sid).last_resumed_at
    assert last_resumed is not None
    cutoff = last_resumed + timedelta(seconds=focus.FOCUS_STALE_SECONDS)
    _login(client, user.username)

    fixed.advance(hours=3)
    first = client.get(f"{API}/today")
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["focus"] is None
    assert first_body["stale_truncated"] is True
    assert first_body["summary"]["totals"]["focus_seconds"] == 60 * 60

    verify = _fresh()
    try:
        persisted = verify.get(FocusSession, sid)
        assert persisted.status == "completed"
        assert persisted.version == 2
        assert persisted.accumulated_seconds == 60 * 60
        assert persisted.last_resumed_at is None
        assert persisted.ended_at == cutoff
        interval = verify.scalar(select(FocusInterval).where(FocusInterval.session_id == sid))
        assert interval.end_at == cutoff
    finally:
        verify.close()

    second = client.get(f"{API}/today")
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert "stale_truncated" not in second_body
    assert second_body["focus"] is None
    verify = _fresh()
    try:
        assert verify.get(FocusSession, sid).version == 2
        assert verify.get(FocusSession, sid).ended_at == cutoff
        assert _count(verify, FocusInterval, session_id=sid) == 1
    finally:
        verify.close()


def test_f1_http_today_auto_finish_read_does_not_commit(client, db_session, monkeypatch) -> None:
    """F1 回归：40 分钟正常 auto-finish 的读取仍不得提交。"""
    user = _make_user(db_session, "b04-f1-auto-finish")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)
    monkeypatch.setattr(study_routes, "clock", fixed)
    started = focus.start_focus(actor, db_session, 25, None, None)
    db_session.commit()
    sid = started["id"]
    _login(client, user.username)

    fixed.advance(seconds=40 * 60)
    response = client.get(f"{API}/today")
    assert response.status_code == 200, response.text
    body = response.json()
    assert "stale_truncated" not in body
    assert body["focus"] is None

    verify = _fresh()
    try:
        persisted = verify.get(FocusSession, sid)
        assert persisted.status == "running"
        assert persisted.version == 1
        assert persisted.accumulated_seconds == 0
        assert persisted.ended_at is None
        interval = verify.scalar(select(FocusInterval).where(FocusInterval.session_id == sid))
        assert interval.end_at == persisted.last_resumed_at
    finally:
        verify.close()


def test_c3_start_precheck_settles_stale(db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b04-c3-start-stale")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)
    old = focus.start_focus(actor, db_session, 25, None, None)
    db_session.commit()

    fixed.advance(hours=3)
    new = focus.start_focus(actor, db_session, 45, None, None)
    db_session.commit()
    assert new["status"] == "running"
    assert new["target_minutes"] == 45
    assert new["stale_truncated"] is True

    verify = _fresh()
    try:
        old_row = verify.get(FocusSession, old["id"])
        assert old_row.status == "completed"
        assert old_row.version == 2
        assert _count(verify, FocusSession, owner_id=user.id) == 2
    finally:
        verify.close()


def test_c3_cross_user_same_key_and_same_user_replay(db_session, monkeypatch) -> None:
    alice = _make_user(db_session, "b04-c3-alice")
    bob = _make_user(db_session, "b04-c3-bob")
    actor_a = _actor(db_session, alice.username)
    actor_b = _actor(db_session, bob.username)
    _fixed_clock(monkeypatch)
    key = "b04-shared-client-key"

    conn_a = _fresh()
    conn_b = _fresh()
    try:
        first_a = focus.start_focus(actor_a, conn_a, 25, None, key)
        conn_a.commit()
        first_b = focus.start_focus(actor_b, conn_b, 25, None, key)
        conn_b.commit()
        assert first_a["id"] != first_b["id"]
        assert conn_a.get(FocusSession, first_a["id"]).client_key is None
        assert conn_b.get(FocusSession, first_b["id"]).client_key is None
    finally:
        conn_a.close()
        conn_b.close()

    retry = _fresh()
    try:
        replay_view = focus.start_focus(actor_a, retry, 25, None, key)
        retry.commit()
        assert replay_view["id"] == first_a["id"]
        assert _count(retry, FocusSession, owner_id=alice.id) == 1
        assert _count(retry, MutationRecord, user_id=alice.id, action="focus.start", key=key) == 1
        assert _count(retry, MutationRecord, user_id=bob.id, action="focus.start", key=key) == 1
    finally:
        retry.close()


def test_c3_clock_rollback_returns_409(db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b04-c3-clock-skew")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)
    started = focus.start_focus(actor, db_session, 25, None, None)
    db_session.commit()
    sid = started["id"]

    fixed.advance(seconds=60)
    fixed.advance(seconds=-120)  # 回拨到开始前
    with pytest.raises(AppError) as pause_error:
        focus.transition(actor, db_session, sid, "pause", 1)
    assert pause_error.value.code == "CLOCK_SKEW"
    assert pause_error.value.status_code == 409
    db_session.rollback()

    with pytest.raises(AppError) as finish_error:
        focus.transition(actor, db_session, sid, "finish", 1)
    assert finish_error.value.code == "CLOCK_SKEW"
    db_session.rollback()

    verify = _fresh()
    try:
        persisted = verify.get(FocusSession, sid)
        assert persisted.status == "running"
        assert persisted.version == 1
        interval = verify.scalar(select(FocusInterval).where(FocusInterval.session_id == sid))
        assert interval.end_at == interval.start_at
    finally:
        verify.close()


def test_c3_double_checkin_one_created_and_unique_conflict_caught(
    db_session, monkeypatch
) -> None:
    user = _make_user(db_session, "b04-c3-checkin-double")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)
    today = fixed.local_date()

    first = checkins.check_in(actor, db_session, "第一次", False, "b04-checkin-1")
    db_session.commit()
    second = checkins.check_in(actor, db_session, "第二次", False, "b04-checkin-2")
    db_session.commit()
    assert first["created"] is True
    assert second["created"] is False
    assert _count(db_session, DailyCheckin, user_id=user.id) == 1

    # 模拟竞态窗口：先由另一连接落一条今日记录，再让本连接的存在性查询看不到它，
    # 真正执行 INSERT 时撞 uq_checkin_user_day；证书层必须捕获并转为 created=false。
    other_user = _make_user(db_session, "b04-c3-checkin-race")
    other_actor = _actor(db_session, other_user.username)
    db_session.add(
        DailyCheckin(user_id=other_user.id, local_date=today, note="先到", share_note=False)
    )
    db_session.commit()

    original = checkins._today_record
    calls = {"n": 0}

    def racing_lookup(db, user_id: int, day: date):
        if user_id == other_user.id and calls["n"] == 0:
            calls["n"] += 1
            return None
        return original(db, user_id, day)

    monkeypatch.setattr(checkins, "_today_record", racing_lookup)
    raced = checkins.check_in(other_actor, db_session, "后到", False, "b04-checkin-race-key")
    db_session.commit()
    assert raced["created"] is False
    assert raced["checkin"]["note"] == "先到"
    assert _count(db_session, DailyCheckin, user_id=other_user.id) == 1
    record = db_session.get(MutationRecord, (other_user.id, "checkin.create", "b04-checkin-race-key"))
    assert record is not None and record.result_json != ""


def test_c3_two_connections_checkin_same_day_no_500(db_session) -> None:
    """两条真实连接、不同幂等键同时首打：只能有一个 created=true，且都不得抛 500。"""
    user = _make_user(db_session, "b04-c3-checkin-threads")
    actor = _actor(db_session, user.username)
    barrier = threading.Barrier(2)
    outcomes: list[dict] = []

    def worker(index: int) -> None:
        db = _fresh()
        try:
            barrier.wait(timeout=5)
            result = checkins.check_in(actor, db, f"并发{index}", False, f"b04-concurrent-{index}")
            db.commit()
            outcomes.append({"index": index, "ok": True, "created": result["created"]})
        except BaseException as exc:  # noqa: BLE001 - 收集后统一断言，避免线程静默失败
            db.rollback()
            outcomes.append({"index": index, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
        finally:
            db.close()

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert not any(thread.is_alive() for thread in threads)
    assert len(outcomes) == 2, outcomes
    assert all(item["ok"] for item in outcomes), outcomes
    assert sorted(item["created"] for item in outcomes) == [False, True]
    assert _count(db_session, DailyCheckin, user_id=user.id) == 1


def test_c3_streak_query_is_bounded(db_session) -> None:
    user = _make_user(db_session, "b04-c3-streak")
    actor = _actor(db_session, user.username)
    today = date(2026, 11, 17)
    db_session.add_all(
        [
            DailyCheckin(
                user_id=user.id,
                local_date=today - timedelta(days=offset),
                note="",
                share_note=False,
            )
            for offset in range(500)
        ]
    )
    db_session.commit()

    statements: list[str] = []

    def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        if "daily_checkin" in statement.lower():
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        streak = checkins.get_streak(actor, db_session, today=today)
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert streak == checkins.MAX_STREAK_DAYS == 366
    assert statements, "未捕获取 streak SQL"
    combined = "\n".join(statements).lower()
    assert "daily_checkin" in combined
    assert "local_date >=" in combined and "local_date <=" in combined
    assert "limit" in combined
    assert "user_id" in combined


# ---------------------------------------------------------------------------
# c4 统计口径与前端/范围
# ---------------------------------------------------------------------------
def test_c4_full_pomodoros_only_completed_in_range(db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b04-c4-pomodoro")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)
    today = fixed.local_date()

    _add_session(
        db_session,
        user.id,
        status="completed",
        target_minutes=25,
        start_at=_local_naive(today, 9, 0),
        end_at=_local_naive(today, 9, 25),
        accumulated_seconds=25 * 60,
    )
    _add_session(
        db_session,
        user.id,
        status="cancelled",
        target_minutes=25,
        start_at=_local_naive(today, 10, 0),
        end_at=_local_naive(today, 10, 25),
        accumulated_seconds=25 * 60,
    )
    _add_session(
        db_session,
        user.id,
        status="completed",
        target_minutes=25,
        start_at=_local_naive(today, 11, 0),
        end_at=_local_naive(today, 11, 10),
        accumulated_seconds=10 * 60,
    )
    previous = today - timedelta(days=1)
    _add_session(
        db_session,
        user.id,
        status="completed",
        target_minutes=25,
        start_at=_local_naive(previous, 20, 0),
        end_at=_local_naive(previous, 20, 25),
        accumulated_seconds=25 * 60,
    )

    data = summary.study_summary(actor, db_session, today, today)
    assert data["totals"]["full_pomodoros"] == 1
    assert data["totals"]["focus_seconds"] == 25 * 60 + 25 * 60 + 10 * 60
    assert sum(item["focus_seconds"] for item in data["days"]) == data["totals"]["focus_seconds"]


def test_c4_range_truncation_reports_requested_range(db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b04-c4-range")
    actor = _actor(db_session, user.username)
    fixed = _fixed_clock(monkeypatch)
    end = fixed.local_date()
    requested_start = date(2025, 1, 1)

    data = summary.study_summary(actor, db_session, requested_start, end)
    expected_start = end - timedelta(days=summary.MAX_STATS_RANGE_DAYS)
    assert data["start"] == expected_start.isoformat()
    assert data["end"] == end.isoformat()
    assert len(data["days"]) == summary.MAX_STATS_RANGE_DAYS + 1
    assert data["totals"]["range_truncated"] is True
    assert data["totals"]["requested_start"] == requested_start.isoformat()
    assert data["totals"]["requested_end"] == end.isoformat()

    short = summary.study_summary(actor, db_session, end - timedelta(days=2), end)
    assert "range_truncated" not in short["totals"]
    assert "requested_start" not in short["totals"]
    assert "requested_end" not in short["totals"]
    assert short["start"] == (end - timedelta(days=2)).isoformat()
    assert len(short["days"]) == 3
