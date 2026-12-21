"""B03-03 Agent 原子确认冻结验收（c1–c4）。

唯一依据：docs/superpowers/plans/2026-11-17-B03-03-Agent原子确认冻结.md。
全部数据只写本进程 B01 临时库；HTTP 走真实登录 + CSRF；双连接并发用独立
SessionLocal；故障注入用 monkeypatch；不访问学校/网络/真实模型/真实库。
"""
from __future__ import annotations

import ast
import hashlib
import json
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session as SASession

from app.agent import runtime
from tests.owner_support import Actor
from app.auth.service import hash_password
from app.core.clock import clock
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.db.models import (
    AgentAction,
    AgentRun,
    AuditLog,
    Conversation,
    MutationRecord,
    StudyPlan,
    StudyTask,
    TaskEvent,
    User,
)
from app.study import service as study

BACKEND_DIR = Path(__file__).resolve().parents[1]
PASSWORD = "agent-confirm-password-2026"
API = "/api/v1"
BROWSER = "http://127.0.0.1:8000"


# ---------------------------------------------------------------------------
# 合成账号 / 登录 / 播种 / 计数 helper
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
        user_id=user.id, role=user.role, session_id=0, status=user.status,
        username=user.username, display_name=user.display_name,
        department=user.department, grade=user.grade,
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


def _snapshot(db, user_id: int) -> dict[str, int]:
    """六类行 + AgentRun 的用户级计数，用于“零残留/零增量”逐项断言。"""
    return {
        "plans": _count(db, StudyPlan, owner_id=user_id),
        "tasks": _count(db, StudyTask, owner_id=user_id),
        "events": _count(db, TaskEvent, owner_id=user_id),
        "audits": _count(db, AuditLog, actor_id=user_id),
        "mutations": _count(db, MutationRecord, user_id=user_id),
        "runs": _count(db, AgentRun, user_id=user_id),
        "actions": _count(db, AgentAction, user_id=user_id),
    }


def _assert_snapshot(db, user_id: int, expected: dict[str, int]) -> None:
    assert _snapshot(db, user_id) == expected


@contextmanager
def _count_outcomes():
    """统计 Session 级顶层 commit/rollback 调用次数。

    ``Session.begin_nested().commit()`` 只触发 SAVEPOINT RELEASE，不会调用
    ``Session.commit``，因此这里的计数恰好对应 HTTP 路由的外层收口。
    """
    commits: list[str] = []
    rollbacks: list[str] = []
    original_commit = SASession.commit
    original_rollback = SASession.rollback

    def counting_commit(self, *args, **kwargs):
        commits.append("commit")
        return original_commit(self, *args, **kwargs)

    def counting_rollback(self, *args, **kwargs):
        rollbacks.append("rollback")
        return original_rollback(self, *args, **kwargs)

    SASession.commit = counting_commit
    SASession.rollback = counting_rollback
    try:
        yield commits, rollbacks
    finally:
        SASession.commit = original_commit
        SASession.rollback = original_rollback


def _plan_payload(title: str = "原子确认计划", days: int = 2) -> dict:
    today = clock.local_date()
    tasks = [
        {
            "title": f"{title}任务{i + 1}",
            "scheduled_date": (today + timedelta(days=i)).isoformat(),
            "estimated_minutes": 25,
            "priority": "normal",
        }
        for i in range(days)
    ]
    return {
        "action_type": "plan.create",
        "plan": {
            "title": title,
            "goal": "B03-03 验收",
            "start_date": today.isoformat(),
            "end_date": (today + timedelta(days=days - 1)).isoformat(),
            "daily_minutes": 60,
            "tasks": tasks,
        },
        "affected_dates": sorted({item["scheduled_date"] for item in tasks}),
        "task_count": len(tasks),
        "total_days": days,
    }


def _seed_task(db_session, user_id: int, title: str = "原子任务", *, plan_id: int | None = None) -> StudyTask:
    task = StudyTask(
        owner_id=user_id,
        plan_id=plan_id,
        title=title,
        scheduled_date=clock.local_date(),
        estimated_minutes=25,
        priority="normal",
        status="todo",
        version=1,
    )
    db_session.add(task)
    db_session.commit()
    return task


def _reschedule_payload(task: StudyTask, *, expected_version: int | None = None) -> dict:
    to_date = task.scheduled_date + timedelta(days=1)
    return {
        "action_type": "task.reschedule",
        "task_id": task.id,
        "title": task.title,
        "from_date": task.scheduled_date.isoformat(),
        "to_date": to_date.isoformat(),
        "expected_version": task.version if expected_version is None else expected_version,
        "affected_dates": [task.scheduled_date.isoformat(), to_date.isoformat()],
    }


def _make_action(
    db_session,
    user_id: int,
    payload: dict,
    *,
    action_type: str | None = None,
    expected_version: int | None = None,
    status: str = "pending",
    expires_at=None,
    result: dict | None = None,
    preview_hash: str | None = None,
) -> AgentAction:
    expires_at = expires_at or (clock.now().replace(tzinfo=None) + timedelta(seconds=settings.agent_preview_ttl_seconds))
    action_type = action_type or payload["action_type"]
    bound_hash = preview_hash or runtime._bound_preview_hash(
        user_id, action_type, payload, expected_version, expires_at
    )
    action = AgentAction(
        run_id=None,
        user_id=user_id,
        action_type=action_type,
        payload_json=json.dumps(payload, ensure_ascii=False),
        summary="B03-03 草案",
        preview_hash=bound_hash,
        expected_version=expected_version,
        status=status,
        expires_at=expires_at,
        result_json=json.dumps(result or {}, ensure_ascii=False),
        mutation_key=f"test-run:{uuid.uuid4().hex}",
    )
    db_session.add(action)
    db_session.commit()
    return action


def _confirm(client, headers: dict[str, str], action: AgentAction, preview_hash: str | None = None):
    return client.post(
        f"{API}/agent/actions/{action.id}/confirm",
        json={"preview_hash": preview_hash or action.preview_hash},
        headers=headers,
    )


def _action_row(db, action_id: int) -> AgentAction:
    return db.get(AgentAction, action_id)


# ---------------------------------------------------------------------------
# c1 单一事务与原子性
# ---------------------------------------------------------------------------
def test_c1_confirm_success_commits_exactly_once(client, db_session) -> None:
    user = _make_user(db_session, "b0303-c1-success")
    payload = _plan_payload()
    action = _make_action(db_session, user.id, payload)
    action_id = action.id
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c1-success-key"}
    baseline_db = _fresh()
    try:
        before = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    with _count_outcomes() as (commits, rollbacks):
        response = _confirm(client, headers, action)
    assert response.status_code == 200, response.text
    assert commits == ["commit"], commits
    assert rollbacks == [], rollbacks

    body = response.json()
    assert body["replayed"] is False
    assert body["action"]["status"] == "succeeded"
    assert body["action"]["result"]["task_count"] == len(payload["plan"]["tasks"])
    verify = _fresh()
    try:
        persisted = _action_row(verify, action_id)
        assert persisted.status == "succeeded"
        assert persisted.confirmed_at is not None
        result = json.loads(persisted.result_json)
        assert result["plan_id"] == body["action"]["result"]["plan_id"]
        assert result["href"] == f"/plans/{result['plan_id']}"
        assert _count(verify, StudyPlan, owner_id=user.id) == before["plans"] + 1
        assert _count(verify, StudyTask, owner_id=user.id) == before["tasks"] + len(payload["plan"]["tasks"])
        assert _count(verify, AuditLog, actor_id=user.id, action="agent.confirmed") == 1
        assert _count(verify, MutationRecord, user_id=user.id, action="agent.confirm") == 1
    finally:
        verify.close()


def test_c1_fault_before_finish_rolls_back_everything(client, db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b0303-c1-before-finish")
    payload = _plan_payload()
    action = _make_action(db_session, user.id, payload)
    action_id = action.id
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c1-before-finish-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    def boom(*args, **kwargs):
        raise AppError("INJECTED_BEFORE_FINISH", "finish 前注入业务异常", 409)

    monkeypatch.setattr(runtime, "finish", boom)
    with _count_outcomes() as (commits, rollbacks):
        response = _confirm(client, headers, action)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "INJECTED_BEFORE_FINISH"
    assert commits == [], commits
    assert rollbacks == ["rollback"], rollbacks

    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)
        persisted = _action_row(verify, action_id)
        assert persisted.status == "pending"  # 不得停在 executing / succeeded / failed
        assert persisted.result_json in ("{}", "", None)
        assert persisted.confirmed_at is None
        assert _count(verify, AuditLog, actor_id=user.id, action="agent.confirmed") == 0
    finally:
        verify.close()


def test_c1_fault_after_finish_rolls_back_everything(client, db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b0303-c1-after-finish")
    payload = _plan_payload()
    action = _make_action(db_session, user.id, payload)
    action_id = action.id
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c1-after-finish-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    original_finish = runtime.finish

    def finish_then_boom(*args, **kwargs):
        original_finish(*args, **kwargs)
        raise AppError("INJECTED_AFTER_FINISH", "finish 后 commit 前注入异常", 409)

    monkeypatch.setattr(runtime, "finish", finish_then_boom)
    with _count_outcomes() as (commits, rollbacks):
        response = _confirm(client, headers, action)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "INJECTED_AFTER_FINISH"
    assert commits == [], commits
    assert rollbacks == ["rollback"], rollbacks

    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)
        persisted = _action_row(verify, action_id)
        assert persisted.status == "pending"
        assert persisted.result_json in ("{}", "", None)
        assert persisted.confirmed_at is None
    finally:
        verify.close()


def test_c1_executing_state_never_visible_cross_connection(client, db_session, monkeypatch) -> None:
    """executing 只在未提交事务内可见；其他连接在业务执行时仍看到 pending。"""
    user = _make_user(db_session, "b0303-c1-visibility")
    payload = _plan_payload()
    action = _make_action(db_session, user.id, payload)
    action_id = action.id
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c1-visibility-key"}
    seen: dict[str, object] = {}
    original_create_plan = study.create_plan

    def probe(actor, db, plan_payload, key):
        seen["self_status"] = db.execute(
            select(AgentAction.status).where(AgentAction.id == action_id)
        ).scalar_one()
        seen["claim_present"] = (
            db.get(MutationRecord, (user.id, "agent.confirm", "b0303-c1-visibility-key")) is not None
        )
        other = _fresh()
        try:
            other_action = other.get(AgentAction, action_id)
            seen["other_status"] = other_action.status
            seen["other_claim"] = other.get(
                MutationRecord, (user.id, "agent.confirm", "b0303-c1-visibility-key")
            )
        finally:
            other.close()
        return original_create_plan(actor, db, plan_payload, key)

    monkeypatch.setattr(study, "create_plan", probe)
    response = _confirm(client, headers, action)
    assert response.status_code == 200, response.text
    assert seen["self_status"] == "executing"  # 本事务内已 flush 中间态
    assert seen["claim_present"] is True  # claim 前置于业务写入
    assert seen["other_status"] == "pending"  # 其他连接看不到 executing
    assert seen["other_claim"] is None  # 未提交的 claim 行同样不可见

    verify = _fresh()
    try:
        assert _action_row(verify, action_id).status == "succeeded"
        assert _count(verify, MutationRecord, user_id=user.id, action="agent.confirm") == 1
    finally:
        verify.close()


# ---------------------------------------------------------------------------
# c2 幂等与并发确认
# ---------------------------------------------------------------------------
def test_c2_same_key_replays_without_second_business(client, db_session) -> None:
    user = _make_user(db_session, "b0303-c2-replay")
    payload = _plan_payload()
    action = _make_action(db_session, user.id, payload)
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c2-replay-key"}

    first = _confirm(client, headers, action)
    assert first.status_code == 200, first.text
    assert first.json()["replayed"] is False

    second = _confirm(client, headers, action)
    assert second.status_code == 200, second.text
    assert second.json() == first.json()  # 回放与首次逐值一致

    verify = _fresh()
    try:
        assert _count(verify, StudyPlan, owner_id=user.id) == 1
        assert _count(verify, StudyTask, owner_id=user.id) == len(payload["plan"]["tasks"])
        assert _count(verify, AuditLog, actor_id=user.id, action="agent.confirmed") == 1
        assert _count(verify, MutationRecord, user_id=user.id, action="agent.confirm") == 1
        record = verify.get(MutationRecord, (user.id, "agent.confirm", "b0303-c2-replay-key"))
        assert json.loads(record.result_json) == first.json()
        assert _action_row(verify, action.id).status == "succeeded"
    finally:
        verify.close()

    # 已 succeeded 的 action 换新 key → 200 回放视图，不新增事件/审计/业务。
    other_headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c2-replay-second-key"}
    third = _confirm(client, other_headers, action)
    assert third.status_code == 200, third.text
    assert third.json()["replayed"] is True
    assert third.json()["action"] == first.json()["action"]
    verify = _fresh()
    try:
        assert _count(verify, StudyPlan, owner_id=user.id) == 1
        assert _count(verify, AuditLog, actor_id=user.id, action="agent.confirmed") == 1
        assert _count(verify, MutationRecord, user_id=user.id, action="agent.confirm") == 2
    finally:
        verify.close()


def test_c2_same_key_different_preview_hash_conflicts(client, db_session) -> None:
    user = _make_user(db_session, "b0303-c2-key-hash")
    payload = _plan_payload()
    action = _make_action(db_session, user.id, payload)
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c2-key-hash-key"}
    first = _confirm(client, headers, action)
    assert first.status_code == 200, first.text
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    conflict = _confirm(client, headers, action, preview_hash="f" * 64)
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "MUTATION_KEY_CONFLICT"

    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)
        assert _count(verify, StudyPlan, owner_id=user.id) == 1
        assert _count(verify, AuditLog, actor_id=user.id, action="agent.confirmed") == 1
        assert _count(verify, MutationRecord, user_id=user.id, action="agent.confirm") == 1
    finally:
        verify.close()


def test_c2_same_key_different_action_conflicts(client, db_session) -> None:
    user = _make_user(db_session, "b0303-c2-key-action")
    first_action = _make_action(db_session, user.id, _plan_payload("首个计划"))
    second_action = _make_action(db_session, user.id, _plan_payload("第二个计划"))
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c2-key-action-key"}
    first = _confirm(client, headers, first_action)
    assert first.status_code == 200, first.text
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    conflict = _confirm(client, headers, second_action)
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "MUTATION_KEY_CONFLICT"

    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)
        assert _count(verify, StudyPlan, owner_id=user.id) == 1
        assert _count(verify, StudyTask, owner_id=user.id) == 2
        assert _action_row(verify, second_action.id).status == "pending"
        assert _count(verify, AuditLog, actor_id=user.id, action="agent.confirmed") == 1
        assert _count(verify, MutationRecord, user_id=user.id, action="agent.confirm") == 1
    finally:
        verify.close()


def test_c2_two_connections_same_key_only_one_lands(client, db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b0303-c2-two-conn")
    payload = _plan_payload()
    action = _make_action(db_session, user.id, payload)
    action_id = action.id
    actor = _actor(db_session, user.username)
    key = "b0303-c2-two-conn-key"

    winner_inside = threading.Event()
    loser_tried = threading.Event()
    original_create_plan = study.create_plan
    winner_db: list = []

    def gated_create_plan(*args, **kwargs):
        db_arg = args[1] if len(args) > 1 else kwargs.get("db")
        if winner_db and db_arg is winner_db[0]:
            winner_inside.set()
            assert loser_tried.wait(5), "对手未在期限内发起确认"
        return original_create_plan(*args, **kwargs)

    monkeypatch.setattr(study, "create_plan", gated_create_plan)

    results: dict[str, object] = {}

    def winner() -> None:
        db = _fresh()
        winner_db.append(db)
        try:
            results["winner"] = runtime.confirm_action(actor, db, action_id, action.preview_hash, key)
            db.commit()
        except BaseException as exc:  # noqa: BLE001 - 线程内错误回传给主线程断言
            results["winner_error"] = exc
            db.rollback()
        finally:
            db.close()

    def loser() -> None:
        try:
            assert winner_inside.wait(5), "赢家未进入业务"
            db = _fresh()
            try:
                db.connection().exec_driver_sql("PRAGMA busy_timeout=200")
                try:
                    results["loser"] = runtime.confirm_action(actor, db, action_id, action.preview_hash, key)
                    db.commit()
                except AppError as exc:
                    results["loser_code"] = exc.code
                    db.rollback()
            finally:
                db.close()
        finally:
            loser_tried.set()

    winner_thread = threading.Thread(target=winner)
    loser_thread = threading.Thread(target=loser)
    winner_thread.start()
    loser_thread.start()
    winner_thread.join(timeout=20)
    loser_thread.join(timeout=20)
    assert not winner_thread.is_alive()
    assert not loser_thread.is_alive()
    assert "winner_error" not in results, results.get("winner_error")
    assert results["winner"]["replayed"] is False
    assert results["loser_code"] == "MUTATION_IN_PROGRESS"

    verify = _fresh()
    try:
        assert _count(verify, StudyPlan, owner_id=user.id) == 1
        assert _count(verify, StudyTask, owner_id=user.id) == len(payload["plan"]["tasks"])
        assert _count(verify, AuditLog, actor_id=user.id, action="agent.confirmed") == 1
        assert _count(verify, MutationRecord, user_id=user.id, action="agent.confirm") == 1
        assert _action_row(verify, action_id).status == "succeeded"
    finally:
        verify.close()

    # 对手同 key 重试 → 回放首次结果，不再执行业务。
    retry = _fresh()
    try:
        replayed = runtime.confirm_action(actor, retry, action_id, action.preview_hash, key)
        assert replayed["replayed"] is False  # 存储结果原样回放
        assert replayed == results["winner"]
        retry.rollback()
    finally:
        retry.close()
    verify = _fresh()
    try:
        assert _count(verify, StudyPlan, owner_id=user.id) == 1
        assert _count(verify, AuditLog, actor_id=user.id, action="agent.confirmed") == 1
    finally:
        verify.close()


def test_c2_business_failure_then_retry_consistent(client, db_session, monkeypatch) -> None:
    user = _make_user(db_session, "b0303-c2-retry")
    payload = _plan_payload()
    action = _make_action(db_session, user.id, payload)
    action_id = action.id
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c2-retry-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    def boom(*args, **kwargs):
        raise AppError("INJECTED_BUSINESS", "业务失败", 409)

    monkeypatch.setattr(study, "create_plan", boom)
    failed = _confirm(client, headers, action)
    assert failed.status_code == 409, failed.text
    assert failed.json()["code"] == "INJECTED_BUSINESS"
    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)
        assert _action_row(verify, action_id).status == "pending"
    finally:
        verify.close()

    monkeypatch.undo()
    retried = _confirm(client, headers, action)
    assert retried.status_code == 200, retried.text
    assert retried.json()["replayed"] is False
    replay = _confirm(client, headers, action)
    assert replay.status_code == 200, replay.text
    assert replay.json() == retried.json()

    verify = _fresh()
    try:
        assert _count(verify, StudyPlan, owner_id=user.id) == 1
        assert _count(verify, StudyTask, owner_id=user.id) == len(payload["plan"]["tasks"])
        assert _count(verify, AuditLog, actor_id=user.id, action="agent.confirmed") == 1
        assert _count(verify, MutationRecord, user_id=user.id, action="agent.confirm") == 1
        assert _action_row(verify, action_id).status == "succeeded"
    finally:
        verify.close()


# ---------------------------------------------------------------------------
# c3 校验拒绝矩阵（每条都断言零残留）
# ---------------------------------------------------------------------------
def test_c3_missing_and_foreign_actions_are_indistinguishable(client, db_session) -> None:
    owner = _make_user(db_session, "b0303-c3-owner")
    other = _make_user(db_session, "b0303-c3-other")
    action = _make_action(db_session, owner.id, _plan_payload())
    csrf = _login(client, other.username)
    foreign_headers = {**csrf, "X-Idempotency-Key": "b0303-c3-foreign-key"}
    missing_headers = {**csrf, "X-Idempotency-Key": "b0303-c3-missing-key"}
    baseline_db = _fresh()
    try:
        baseline_owner = _snapshot(baseline_db, owner.id)
        baseline_other = _snapshot(baseline_db, other.id)
    finally:
        baseline_db.close()

    foreign = _confirm(client, foreign_headers, action)
    missing = client.post(
        f"{API}/agent/actions/999999/confirm",
        json={"preview_hash": "0" * 64},
        headers=missing_headers,
    )
    assert foreign.status_code == 404, foreign.text
    assert missing.status_code == 404, missing.text
    foreign_body = {k: v for k, v in foreign.json().items() if k != "request_id"}
    missing_body = {k: v for k, v in missing.json().items() if k != "request_id"}
    assert foreign_body == missing_body

    verify = _fresh()
    try:
        _assert_snapshot(verify, owner.id, baseline_owner)
        _assert_snapshot(verify, other.id, baseline_other)
        assert _action_row(verify, action.id).status == "pending"
        assert _count(verify, StudyPlan, owner_id=owner.id) == 0
        assert _count(verify, StudyPlan, owner_id=other.id) == 0
        assert _count(verify, MutationRecord, user_id=other.id) == 0
        assert _count(verify, AuditLog, actor_id=other.id, action="agent.confirmed") == 0
    finally:
        verify.close()


def test_c3_cancelled_conflict_with_zero_residue(client, db_session) -> None:
    user = _make_user(db_session, "b0303-c3-cancelled")
    action = _make_action(db_session, user.id, _plan_payload(), status="cancelled")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c3-cancelled-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    response = _confirm(client, headers, action)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "ACTION_CANCELLED"

    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)
        assert _action_row(verify, action.id).status == "cancelled"
    finally:
        verify.close()


def test_c3_succeeded_replays_without_new_event_or_audit(client, db_session) -> None:
    user = _make_user(db_session, "b0303-c3-succeeded")
    stored = {"plan_id": 4242, "task_count": 3, "href": "/plans/4242"}
    action = _make_action(
        db_session, user.id, _plan_payload(), status="succeeded", result=stored
    )
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c3-succeeded-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    response = _confirm(client, headers, action)
    assert response.status_code == 200, response.text
    assert response.json()["replayed"] is True
    assert response.json()["action"]["result"] == stored

    verify = _fresh()
    try:
        # 唯一允许的新增是本次新 key 的幂等结果行；事件/审计/业务行零增量。
        _assert_snapshot(verify, user.id, {**baseline, "mutations": baseline["mutations"] + 1})
        assert _count(verify, MutationRecord, key="b0303-c3-succeeded-key") == 1
    finally:
        verify.close()


def test_c3_expired_marks_state_only_inside_transaction(client, db_session) -> None:
    user = _make_user(db_session, "b0303-c3-expired")
    past = clock.now().replace(tzinfo=None) - timedelta(minutes=1)
    action = _make_action(db_session, user.id, _plan_payload(), expires_at=past)
    action_id = action.id
    actor = _actor(db_session, user.username)
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c3-expired-http-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    with pytest.raises(AppError) as caught:
        runtime.confirm_action(actor, db_session, action_id, action.preview_hash, "b0303-c3-expired-key")
    assert caught.value.code == "ACTION_EXPIRED"
    db_session.expire_all()
    assert db_session.get(AgentAction, action_id).status == "expired"  # 事务内可见
    db_session.rollback()

    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)  # 事务外随回滚复原
        assert _action_row(verify, action_id).status == "pending"  # 事务外随回滚复原
        assert _count(verify, StudyPlan, owner_id=user.id) == 0
        assert _count(verify, MutationRecord, user_id=user.id) == 0
        assert _count(verify, AuditLog, actor_id=user.id, action="agent.confirmed") == 0
    finally:
        verify.close()

    response = _confirm(client, headers, action)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "ACTION_EXPIRED"
    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)
        assert _action_row(verify, action_id).status == "pending"
        assert _count(verify, StudyPlan, owner_id=user.id) == 0
        assert _count(verify, MutationRecord, user_id=user.id) == 0
    finally:
        verify.close()


def test_c3_preview_hash_mismatch_zero_residue(client, db_session) -> None:
    user = _make_user(db_session, "b0303-c3-hash")
    action = _make_action(db_session, user.id, _plan_payload())
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c3-hash-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    response = _confirm(client, headers, action, preview_hash="a" * 64)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "PREVIEW_MISMATCH"

    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)
        assert _action_row(verify, action.id).status == "pending"
    finally:
        verify.close()


def test_c3_tampered_payload_rejected_zero_residue(client, db_session) -> None:
    user = _make_user(db_session, "b0303-c3-tamper")
    payload = _plan_payload()
    action = _make_action(db_session, user.id, payload)
    original_hash = action.preview_hash
    tampered = json.loads(json.dumps(payload, ensure_ascii=False))
    tampered["plan"]["title"] = "被篡改的计划"
    action.payload_json = json.dumps(tampered, ensure_ascii=False)
    db_session.commit()
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c3-tamper-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    response = _confirm(client, headers, action, preview_hash=original_hash)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "PREVIEW_MISMATCH"

    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)
        assert _action_row(verify, action.id).status == "pending"
        assert _count(verify, StudyPlan, owner_id=user.id) == 0
        assert _count(verify, StudyTask, owner_id=user.id) == 0
        assert _count(verify, MutationRecord, user_id=user.id) == 0
        assert _count(verify, AuditLog, actor_id=user.id, action="agent.confirmed") == 0
    finally:
        verify.close()


def test_c3_expected_version_conflict_keeps_pending(client, db_session) -> None:
    user = _make_user(db_session, "b0303-c3-version")
    actor = _actor(db_session, user.username)
    task = _seed_task(db_session, user.id, "会先被改的任务")
    payload = _reschedule_payload(task, expected_version=task.version)
    action = _make_action(
        db_session, user.id, payload,
        action_type="task.reschedule",
        expected_version=task.version,
    )
    # 草案生成后任务被他人合法修改：version 1 → 2。
    study.update_task(actor, db_session, task.id, {"title": "已先行修改", "expected_version": 1}, None)
    db_session.commit()
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c3-version-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    response = _confirm(client, headers, action)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "VERSION_CONFLICT"

    verify = _fresh()
    try:
        persisted = _action_row(verify, action.id)
        assert persisted.status == "pending"  # 不得被改写为 failed/executing
        assert _snapshot(verify, user.id) == baseline  # 零业务写入、零审计、零幂等行
        refreshed = verify.get(StudyTask, task.id)
        assert refreshed.version == 2
        assert refreshed.title == "已先行修改"
        assert refreshed.scheduled_date == task.scheduled_date
    finally:
        verify.close()


@pytest.mark.parametrize("status", ["executing", "failed"])
def test_c3_intermediate_status_invalid_state(client, db_session, status: str) -> None:
    user = _make_user(db_session, f"b0303-c3-{status}")
    action = _make_action(db_session, user.id, _plan_payload(), status=status)
    headers = {**_login(client, user.username), "X-Idempotency-Key": f"b0303-c3-{status}-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    response = _confirm(client, headers, action)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "ACTION_INVALID_STATE"

    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)
        assert _action_row(verify, action.id).status == status
    finally:
        verify.close()


def test_c3_old_payload_only_hash_is_rejected(client, db_session) -> None:
    """B03-02 之前生成的旧草案（只 hash payload）必须明确拒绝，不做兼容降级。"""
    user = _make_user(db_session, "b0303-c3-old-draft")
    payload = _plan_payload()
    old_hash = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    action = _make_action(
        db_session, user.id, payload, preview_hash=old_hash
    )
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c3-old-draft-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    response = _confirm(client, headers, action)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "PREVIEW_MISMATCH"
    assert response.json()["code"] != "AGENT_CONFIRM_UNAVAILABLE"

    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)
        assert _action_row(verify, action.id).status == "pending"
        assert _count(verify, StudyPlan, owner_id=user.id) == 0
        assert _count(verify, MutationRecord, user_id=user.id) == 0
    finally:
        verify.close()


# ---------------------------------------------------------------------------
# c4 / §2.7 澄清与范围
# ---------------------------------------------------------------------------
def test_c4_run_agent_draft_confirms_end_to_end(client, db_session) -> None:
    """run_agent 生成草案与 confirm 校验共用绑定指纹：同一批算法必须端到端自洽。"""
    user = _make_user(db_session, "b0303-c4-e2e")
    run_headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c4-e2e-run-key"}
    run = client.post(
        f"{API}/agent/runs",
        json={"message": "帮我制定一个数据结构复习计划，每天 90 分钟"},
        headers=run_headers,
    )
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["action"] is not None
    assert body["action"]["action_type"] == "plan.create"
    preview_hash = body["action"]["preview_hash"]
    assert preview_hash == runtime._bound_preview_hash(
        user.id,
        body["action"]["action_type"],
        body["action"]["preview"],
        body["action"]["expected_version"],
        # 从返回的 UTC 字符串还原后再按同一规则重建。
        datetime.fromisoformat(body["action"]["expires_at"].replace("Z", "+00:00")).replace(tzinfo=None),
    )

    confirm_headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-c4-e2e-confirm-key"}
    confirmed = client.post(
        f"{API}/agent/actions/{body['action']['id']}/confirm",
        json={"preview_hash": preview_hash},
        headers=confirm_headers,
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["action"]["status"] == "succeeded"
    assert confirmed.json()["action"]["result"]["task_count"] > 0

    verify = _fresh()
    try:
        assert _count(verify, StudyPlan, owner_id=user.id) == 1
        assert _count(verify, StudyTask, owner_id=user.id) == confirmed.json()["action"]["result"]["task_count"]
        assert _count(verify, MutationRecord, user_id=user.id, action="agent.run") == 1
        assert _count(verify, MutationRecord, user_id=user.id, action="agent.confirm") == 1
    finally:
        verify.close()


def test_c4_no_agent_confirm_unavailable_in_backend() -> None:
    offenders = []
    for path in (BACKEND_DIR / "app").rglob("*.py"):
        if "AGENT_CONFIRM_UNAVAILABLE" in path.read_text(encoding="utf-8"):
            offenders.append(str(path.relative_to(BACKEND_DIR)))
    assert offenders == []


def test_c4_confirm_action_ast_claim_first_no_commit_rollback() -> None:
    source = (BACKEND_DIR / "app/agent/runtime.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    function = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "confirm_action"
    )
    calls = [
        node for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]
    assert [call.func.attr for call in calls if call.func.attr in {"commit", "rollback"}] == []

    claim_lines = [
        node.lineno for node in ast.walk(function)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "claim"
    ]
    assert claim_lines, "confirm_action 必须在最前面调用 claim"
    write_lines = []
    for node in ast.walk(function):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in {"execute", "create_plan", "update_task"}:
            write_lines.append(node.lineno)
        if isinstance(func, ast.Name) and func.id in {"finish", "audit"}:
            write_lines.append(node.lineno)
    assert write_lines, "应当能定位到业务/状态/审计/幂等写入"
    assert min(claim_lines) < min(write_lines)


def test_clarify_multi_task_is_zero_write_and_no_default(client, db_session) -> None:
    user = _make_user(db_session, "b0303-clarify")
    first = _seed_task(db_session, user.id, "线性代数复习")
    second = _seed_task(db_session, user.id, "概率论复习")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-clarify-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()

    response = client.post(
        f"{API}/agent/runs",
        json={"message": "把任务推迟到后天"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["action"] is None
    assert body["run"]["id"] is None
    assert body["run"]["intent"] == "clarify"
    candidates = body["clarify"]["candidates"]
    assert len(candidates) == 2
    assert {item["title"] for item in candidates} == {"线性代数复习", "概率论复习"}
    assert {item["id"] for item in candidates} == {first.id, second.id}
    assert all(set(item) == {"id", "title", "scheduled_date"} for item in candidates)
    assert "指定" in body["clarify"]["reason"]
    # 不得默认选中第一个：响应里没有任何 action/preview_hash/task 选中标记。
    assert "preview_hash" not in body
    assert "task_id" not in body["clarify"]

    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)  # 零 AgentRun/AgentAction/幂等/业务/审计
    finally:
        verify.close()


def test_clarify_caps_candidates_at_five(client, db_session) -> None:
    user = _make_user(db_session, "b0303-clarify-cap")
    for index in range(7):
        _seed_task(db_session, user.id, f"候选任务{index + 1}")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-clarify-cap-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, user.id)
    finally:
        baseline_db.close()
    response = client.post(
        f"{API}/agent/runs",
        json={"message": "把任务推迟到后天"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["action"] is None
    assert len(body["clarify"]["candidates"]) == 5
    assert "补充更多条件" in body["clarify"]["reason"]

    verify = _fresh()
    try:
        _assert_snapshot(verify, user.id, baseline)
        assert _count(verify, AgentRun, user_id=user.id) == 0
        assert _count(verify, AgentAction, user_id=user.id) == 0
        assert _count(verify, MutationRecord, user_id=user.id) == 0
    finally:
        verify.close()


def test_clarify_followup_with_title_creates_action(client, db_session) -> None:
    # 标题避开 plan 关键词（计划/安排/规划/复习/备考/冲刺）：意图规则沿用现状，
    # B03-03 不扩张解析范围；复用原消息 + 候选标题即可唯一命中目标。
    user = _make_user(db_session, "b0303-clarify-follow")
    first = _seed_task(db_session, user.id, "操作系统作业")
    _seed_task(db_session, user.id, "计算机网络作业")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "b0303-clarify-follow-key"}

    response = client.post(
        f"{API}/agent/runs",
        json={"message": f"把任务推迟到后天 {first.title}"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("clarify") is None
    assert body["action"] is not None
    assert body["action"]["action_type"] == "task.reschedule"
    assert body["action"]["preview"]["task_id"] == first.id
    assert body["action"]["status"] == "pending"
    assert body["run"]["id"] is not None

    verify = _fresh()
    try:
        assert _count(verify, AgentRun, user_id=user.id) == 1
        assert _count(verify, AgentAction, user_id=user.id) == 1
        assert _count(verify, MutationRecord, user_id=user.id, action="agent.run") == 1
        assert _count(verify, StudyPlan, owner_id=user.id) == 0  # 草案不写业务行
    finally:
        verify.close()


def test_run_agent_conversation_ownership_404(client, db_session) -> None:
    owner = _make_user(db_session, "b0303-conv-owner")
    other = _make_user(db_session, "b0303-conv-other")
    own = Conversation(user_id=owner.id, scope="study", title="自己的会话")
    foreign = Conversation(user_id=other.id, scope="study", title="别人的会话")
    deleted = Conversation(user_id=owner.id, scope="study", title="已删会话", deleted_at=clock.now().replace(tzinfo=None))
    db_session.add_all([own, foreign, deleted])
    db_session.commit()
    headers = {**_login(client, owner.username), "X-Idempotency-Key": "b0303-conv-key"}

    ok = client.post(f"{API}/agent/runs", json={"message": "最近学得怎么样", "conversation_id": own.id}, headers=headers)
    assert ok.status_code == 200, ok.text
    assert ok.json()["run"]["id"] is not None
    foreign_headers = {**_login(client, owner.username), "X-Idempotency-Key": "b0303-conv-foreign-key"}
    baseline_db = _fresh()
    try:
        baseline_foreign = _snapshot(baseline_db, owner.id)
    finally:
        baseline_db.close()
    foreign_response = client.post(
        f"{API}/agent/runs", json={"message": "最近学得怎么样", "conversation_id": foreign.id}, headers=foreign_headers
    )
    verify = _fresh()
    try:
        _assert_snapshot(verify, owner.id, baseline_foreign)
    finally:
        verify.close()

    deleted_headers = {**_login(client, owner.username), "X-Idempotency-Key": "b0303-conv-deleted-key"}
    baseline_db = _fresh()
    try:
        baseline = _snapshot(baseline_db, owner.id)
    finally:
        baseline_db.close()
    deleted_response = client.post(
        f"{API}/agent/runs", json={"message": "最近学得怎么样", "conversation_id": deleted.id}, headers=deleted_headers
    )
    assert foreign_response.status_code == 404, foreign_response.text
    assert deleted_response.status_code == 404, deleted_response.text
    assert foreign_response.json()["code"] == "NOT_FOUND"
    assert deleted_response.json()["code"] == "NOT_FOUND"

    verify = _fresh()
    try:
        _assert_snapshot(verify, owner.id, baseline)
        assert _count(verify, AgentRun, user_id=owner.id) == 1
        assert _count(verify, MutationRecord, user_id=owner.id, action="agent.run") == 1
    finally:
        verify.close()
