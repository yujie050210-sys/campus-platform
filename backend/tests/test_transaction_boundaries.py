"""B03-02 请求事务与全入口 CAS 冻结验收（c1–c4）。

唯一依据：docs/superpowers/plans/2026-11-16-B03-02事务与CAS冻结.md。
全部数据只写本进程 B01 临时库；HTTP 走真实登录 + CSRF；双连接并发用独立
SessionLocal；故障注入用 monkeypatch；不访问学校/网络/真实模型/真实库。
不删除/skip/xfail 任何旧负例；本文件为纯新增。
"""
from __future__ import annotations

import ast
import json
import sqlite3
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from tests.owner_support import Actor
from app.auth.service import hash_password
from app.core.clock import clock
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.core.idempotency import Claim, claim, finish, remember, replay
from app.db.models import (
    AgentAction,
    AgentRun,
    AuditLog,
    DailyCheckin,
    FocusSession,
    MutationRecord,
    StudyPlan,
    StudyTask,
    TaskEvent,
    User,
)
from app.study import service as study

BACKEND_DIR = Path(__file__).resolve().parents[1]
PASSWORD = "transaction-boundary-password-2026"
API = "/api/v1"
BROWSER = "http://127.0.0.1:8000"


# ---------------------------------------------------------------------------
# 合成账号 / 登录 / 播种 / 计数 helper
# ---------------------------------------------------------------------------
def _make_user(db_session, username: str, role: str = "student") -> User:
    user = User(
        username=username,
        password_hash=hash_password(PASSWORD),
        role=role,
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


def _seed(db_session, user_id: int, *, plan_status: str = "active", task_status: str = "todo", with_plan: bool = True):
    plan = None
    if with_plan:
        plan = StudyPlan(
            owner_id=user_id, title="边界计划", goal="", start_date=clock.local_date(),
            end_date=clock.local_date() + timedelta(days=7), daily_minutes=60, status=plan_status, version=1,
        )
        db_session.add(plan)
        db_session.flush()
    task = StudyTask(
        owner_id=user_id, plan_id=plan.id if plan else None, title="边界任务",
        scheduled_date=clock.local_date(), estimated_minutes=25, priority="normal",
        status=task_status, version=1,
    )
    db_session.add(task)
    db_session.commit()
    return plan, task


def _count(db, model, **filters) -> int:
    stmt = select(func.count()).select_from(model)
    for key, value in filters.items():
        stmt = stmt.where(getattr(model, key) == value)
    return db.scalar(stmt) or 0


def _fresh():
    return SessionLocal()


# ---------------------------------------------------------------------------
# c1 外层事务与回滚
# ---------------------------------------------------------------------------
# 冻结 §2.1：这些模块的公开写函数体内禁止 commit/rollback（只 flush）。
_WRITE_FUNCTIONS = {
    "app/study/service.py": [
        "create_plan", "create_task", "update_plan", "delete_plan", "update_task",
        "complete_task", "reopen_task", "archive_task",
    ],
    "app/study/focus.py": ["start_focus", "transition", "current_focus"],
    "app/study/checkins.py": ["check_in"],
    "app/knowledge/service.py": ["delete_personal_document"],
    "app/agent/runtime.py": ["run_agent", "confirm_action", "cancel_action"],
}


def _commit_rollback_calls(node: ast.AST) -> list[str]:
    found = []
    for child in ast.walk(node):
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
            if child.func.attr in {"commit", "rollback"}:
                found.append(f"{child.func.attr}@L{child.lineno}")
    return found


def test_c1_ast_write_functions_have_no_commit_or_rollback() -> None:
    for rel, names in _WRITE_FUNCTIONS.items():
        source = (BACKEND_DIR / rel).read_text(encoding="utf-8")
        tree = ast.parse(source)
        functions = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for name in names:
            assert name in functions, f"{rel} 缺少写函数 {name}"
            calls = _commit_rollback_calls(functions[name])
            assert calls == [], f"{rel}:{name} 体内仍有 commit/rollback：{calls}"


def test_c1_normal_create_plan_commits_once(client, db_session) -> None:
    user = _make_user(db_session, "c1-normal")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "c1-normal-key"}
    payload = {"title": "一次提交计划", "daily_minutes": 60, "tasks": [{"title": "任务一"}]}
    response = client.post(f"{API}/plans", json=payload, headers=headers)
    assert response.status_code == 200, response.text
    plan_id = response.json()["plan"]["id"]

    verify = _fresh()
    try:
        assert verify.get(StudyPlan, plan_id) is not None
        assert _count(verify, StudyTask, plan_id=plan_id) == 1
        assert _count(verify, MutationRecord, key="c1-normal-key") == 1
        record = verify.get(MutationRecord, (user.id, "plan.create", "c1-normal-key"))
        assert json.loads(record.result_json)["plan"]["id"] == plan_id
    finally:
        verify.close()


def test_c1_business_fault_rolls_back_everything(client, db_session, monkeypatch) -> None:
    user = _make_user(db_session, "c1-fault")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "c1-fault-key"}

    def boom(*args, **kwargs):
        raise AppError("INJECTED_FAULT", "注入业务异常", 409)

    # 业务已 flush 计划/任务/幂等认领行后，remember 注入异常 → HTTP 层必须整体 rollback。
    monkeypatch.setattr(study, "remember", boom)
    payload = {"title": "半写计划", "daily_minutes": 60, "tasks": [{"title": "半写任务"}]}
    response = client.post(f"{API}/plans", json=payload, headers=headers)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "INJECTED_FAULT"

    verify = _fresh()
    try:
        assert _count(verify, StudyPlan, owner_id=user.id) == 0
        assert _count(verify, StudyTask, owner_id=user.id) == 0
        assert _count(verify, TaskEvent, owner_id=user.id) == 0
        assert _count(verify, MutationRecord, user_id=user.id) == 0
    finally:
        verify.close()


def test_c1_read_endpoint_does_not_commit(db_session) -> None:
    from app.study import focus

    user = _make_user(db_session, "c1-read")
    actor = _actor(db_session, user.username)
    # 构造一个已到期的运行中专注会话：读端点 current_focus 会 auto-finish（只 flush）。
    past = clock.now().replace(tzinfo=None) - timedelta(minutes=40)
    session = FocusSession(
        owner_id=user.id, status="running", target_minutes=25, started_at=past,
        last_resumed_at=past, accumulated_seconds=0, version=1,
    )
    db_session.add(session)
    db_session.commit()
    session_id = session.id

    # 读路径（不 commit）：返回 None（预览已结束），但 DB 不应被提交修改。
    result = focus.current_focus(actor, db_session)
    assert result is None
    db_session.rollback()  # 模拟 get_db 关闭未提交事务

    verify = _fresh()
    try:
        persisted = verify.get(FocusSession, session_id)
        assert persisted.status == "running"  # 读端点未提交 auto-finish
        assert persisted.version == 1
    finally:
        verify.close()


def test_c1_update_task_single_commit_version_plus_one(client, db_session) -> None:
    user = _make_user(db_session, "c1-update")
    _, task = _seed(db_session, user.id)
    headers = {**_login(client, user.username), "X-Idempotency-Key": "c1-update-key"}
    response = client.patch(
        f"{API}/tasks/{task.id}",
        json={"title": "改名一次", "expected_version": task.version},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["version"] == task.version + 1

    verify = _fresh()
    try:
        persisted = verify.get(StudyTask, task.id)
        assert persisted.version == task.version + 1  # 旧双 commit 不会导致 +2
        assert persisted.title == "改名一次"
    finally:
        verify.close()


# ---------------------------------------------------------------------------
# c2 幂等原子与失效
# ---------------------------------------------------------------------------
def test_c2_claim_new_finish_replay_roundtrip(db_session) -> None:
    user = _make_user(db_session, "c2-roundtrip")
    payload = {"title": "幂等"}
    result = {"plan_id": 7}
    first = claim(db_session, "rt-key", user.id, "plan.create", payload)
    assert isinstance(first, Claim) and first.kind == "new" and first.result is None
    finish(db_session, "rt-key", user.id, "plan.create", payload, result)
    db_session.commit()
    again = claim(db_session, "rt-key", user.id, "plan.create", payload)
    assert again.kind == "replay" and again.result == result
    assert _count(db_session, MutationRecord, key="rt-key") == 1


def test_c2_dual_connection_one_business_one_replay(db_session) -> None:
    user = _make_user(db_session, "c2-dual")
    payload = {"title": "双连接"}
    result = {"plan_id": 11}
    conn_a = _fresh()
    try:
        assert claim(conn_a, "dual-key", user.id, "plan.create", payload).kind == "new"
        finish(conn_a, "dual-key", user.id, "plan.create", payload, result)
        conn_a.commit()
    finally:
        conn_a.close()

    conn_b = _fresh()
    try:
        replayed = claim(conn_b, "dual-key", user.id, "plan.create", payload)
        assert replayed.kind == "replay" and replayed.result == result
        conn_b.commit()
    finally:
        conn_b.close()

    verify = _fresh()
    try:
        assert _count(verify, MutationRecord, key="dual-key") == 1
    finally:
        verify.close()


def test_c2_concurrent_claim_unfinished_is_in_progress(db_session) -> None:
    user = _make_user(db_session, "c2-inprogress")
    payload = {"title": "进行中"}
    conn_a = _fresh()
    try:
        assert claim(conn_a, "ip-key", user.id, "plan.create", payload).kind == "new"
        conn_a.commit()  # 认领但未 finish（结果空）
    finally:
        conn_a.close()

    conn_b = _fresh()
    try:
        with pytest.raises(AppError) as caught:
            claim(conn_b, "ip-key", user.id, "plan.create", payload)
        assert caught.value.code == "MUTATION_IN_PROGRESS"
        assert caught.value.status_code == 409
    finally:
        conn_b.close()


def test_c2_race_integrity_error_reread_replay(db_session, monkeypatch) -> None:
    user = _make_user(db_session, "c2-race-replay")
    payload = {"title": "竞态"}
    result = {"plan_id": 13}
    opponent = _fresh()
    try:
        claim(opponent, "race-key", user.id, "plan.create", payload)
        finish(opponent, "race-key", user.id, "plan.create", payload, result)
        opponent.commit()
    finally:
        opponent.close()

    racer = _fresh()
    try:
        original_get = racer.get
        calls = {"n": 0}

        def stale_get(model, pk):
            calls["n"] += 1
            if calls["n"] == 1:
                return None  # 模拟陈旧读：对手已提交但本连接首读未见
            return original_get(model, pk)

        monkeypatch.setattr(racer, "get", stale_get)
        # 首读 None → SAVEPOINT 插入撞唯一约束 → 回滚重读 → 对手已写结果 → replay（不空跑业务）。
        claimed = claim(racer, "race-key", user.id, "plan.create", payload)
        assert claimed.kind == "replay" and claimed.result == result
        assert calls["n"] >= 2
        racer.commit()
    finally:
        racer.close()
    assert _count(db_session, MutationRecord, key="race-key") == 1


def test_c2_race_integrity_error_reread_in_progress(db_session, monkeypatch) -> None:
    user = _make_user(db_session, "c2-race-ip")
    payload = {"title": "竞态进行中"}
    opponent = _fresh()
    try:
        claim(opponent, "race-ip-key", user.id, "plan.create", payload)
        opponent.commit()  # 认领未写结果
    finally:
        opponent.close()

    racer = _fresh()
    try:
        original_get = racer.get
        calls = {"n": 0}

        def stale_get(model, pk):
            calls["n"] += 1
            return None if calls["n"] == 1 else original_get(model, pk)

        monkeypatch.setattr(racer, "get", stale_get)
        with pytest.raises(AppError) as caught:
            claim(racer, "race-ip-key", user.id, "plan.create", payload)
        assert caught.value.code == "MUTATION_IN_PROGRESS"
        racer.rollback()
    finally:
        racer.close()


def test_c2_different_payload_conflict(db_session) -> None:
    user = _make_user(db_session, "c2-payload")
    claim(db_session, "pf-key", user.id, "plan.create", {"title": "甲"})
    finish(db_session, "pf-key", user.id, "plan.create", {"title": "甲"}, {"r": 1})
    db_session.commit()
    with pytest.raises(AppError) as caught:
        claim(db_session, "pf-key", user.id, "plan.create", {"title": "乙"})
    assert caught.value.code == "MUTATION_KEY_CONFLICT"
    assert caught.value.status_code == 409


def test_c2_different_user_action_same_key_independent(db_session) -> None:
    alice = _make_user(db_session, "c2-alice")
    bob = _make_user(db_session, "c2-bob")
    assert claim(db_session, "shared", alice.id, "plan.create", {"a": 1}).kind == "new"
    finish(db_session, "shared", alice.id, "plan.create", {"a": 1}, {"r": "alice-plan"})
    assert claim(db_session, "shared", bob.id, "plan.create", {"a": 1}).kind == "new"
    finish(db_session, "shared", bob.id, "plan.create", {"a": 1}, {"r": "bob-plan"})
    assert claim(db_session, "shared", alice.id, "task.create", {"a": 1}).kind == "new"
    finish(db_session, "shared", alice.id, "task.create", {"a": 1}, {"r": "alice-task"})
    db_session.commit()
    assert claim(db_session, "shared", alice.id, "plan.create", {"a": 1}).result == {"r": "alice-plan"}
    assert claim(db_session, "shared", bob.id, "plan.create", {"a": 1}).result == {"r": "bob-plan"}
    assert claim(db_session, "shared", alice.id, "task.create", {"a": 1}).result == {"r": "alice-task"}
    assert _count(db_session, MutationRecord, key="shared") == 3


def test_c2_invalidated_status_rejected(db_session) -> None:
    user = _make_user(db_session, "c2-invalid")
    claim(db_session, "inv-key", user.id, "plan.create", {"a": 1})
    finish(db_session, "inv-key", user.id, "plan.create", {"a": 1}, {"r": 1})
    db_session.commit()
    record = db_session.get(MutationRecord, (user.id, "plan.create", "inv-key"))
    record.status = "invalidated"
    db_session.commit()
    with pytest.raises(AppError) as caught:
        claim(db_session, "inv-key", user.id, "plan.create", {"a": 1})
    assert caught.value.code == "MUTATION_KEY_INVALID"
    assert caught.value.status_code == 409


def test_c2_expired_rejected(db_session) -> None:
    user = _make_user(db_session, "c2-expired")
    past = clock.now().replace(tzinfo=None) - timedelta(seconds=1)
    claim(db_session, "exp-key", user.id, "plan.create", {"a": 1}, expires_at=past)
    finish(db_session, "exp-key", user.id, "plan.create", {"a": 1}, {"r": 1})
    db_session.commit()
    with pytest.raises(AppError) as caught:
        claim(db_session, "exp-key", user.id, "plan.create", {"a": 1})
    assert caught.value.code == "MUTATION_KEY_EXPIRED"
    assert caught.value.status_code == 409


def test_c2_not_yet_expired_replays(db_session) -> None:
    user = _make_user(db_session, "c2-future")
    future = clock.now().replace(tzinfo=None) + timedelta(hours=1)
    claim(db_session, "fut-key", user.id, "plan.create", {"a": 1}, expires_at=future)
    finish(db_session, "fut-key", user.id, "plan.create", {"a": 1}, {"r": 9})
    db_session.commit()
    assert claim(db_session, "fut-key", user.id, "plan.create", {"a": 1}).result == {"r": 9}


def test_c2_different_target_conflict(db_session) -> None:
    user = _make_user(db_session, "c2-target")
    payload = {"title": "同内容"}
    claim(db_session, "tgt-key", user.id, "task.update", payload, target="task:1")
    finish(db_session, "tgt-key", user.id, "task.update", payload, {"r": 1}, target="task:1")
    db_session.commit()
    with pytest.raises(AppError) as caught:
        claim(db_session, "tgt-key", user.id, "task.update", payload, target="task:2")
    assert caught.value.code == "MUTATION_KEY_CONFLICT"


def test_c2_resource_refs_records_target(db_session) -> None:
    user = _make_user(db_session, "c2-refs")
    claim(db_session, "ref-key", user.id, "task.update", {"a": 1}, target="task:42")
    finish(db_session, "ref-key", user.id, "task.update", {"a": 1}, {"r": 1}, target="task:42")
    db_session.commit()
    record = db_session.get(MutationRecord, (user.id, "task.update", "ref-key"))
    assert json.loads(record.resource_refs_json) == ["task:42"]
    # 无 target → []
    claim(db_session, "ref-none", user.id, "plan.create", {"a": 1})
    finish(db_session, "ref-none", user.id, "plan.create", {"a": 1}, {"r": 1})
    db_session.commit()
    assert db_session.get(MutationRecord, (user.id, "plan.create", "ref-none")).resource_refs_json == "[]"


def test_c2_empty_key_writes_no_row(db_session) -> None:
    user = _make_user(db_session, "c2-empty")
    assert claim(db_session, None, user.id, "plan.create", {"a": 1}).kind == "new"
    finish(db_session, None, user.id, "plan.create", {"a": 1}, {"r": 1})
    db_session.commit()
    assert _count(db_session, MutationRecord, user_id=user.id) == 0


def test_c2_business_failure_then_retry_consistent(client, db_session, monkeypatch) -> None:
    user = _make_user(db_session, "c2-retry")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "c2-retry-key"}
    payload = {"title": "失败后重试", "daily_minutes": 60}

    def boom(*args, **kwargs):
        raise AppError("INJECTED_FAULT", "注入业务异常", 409)

    monkeypatch.setattr(study, "remember", boom)
    failed = client.post(f"{API}/plans", json=payload, headers=headers)
    assert failed.status_code == 409
    monkeypatch.undo()

    verify = _fresh()
    try:
        assert _count(verify, StudyPlan, owner_id=user.id) == 0
        assert _count(verify, MutationRecord, user_id=user.id) == 0
    finally:
        verify.close()

    first = client.post(f"{API}/plans", json=payload, headers=headers)
    assert first.status_code == 200, first.text
    second = client.post(f"{API}/plans", json=payload, headers=headers)
    assert second.status_code == 200, second.text
    assert first.json()["plan"]["id"] == second.json()["plan"]["id"]

    verify = _fresh()
    try:
        assert _count(verify, StudyPlan, owner_id=user.id) == 1
        assert _count(verify, MutationRecord, key="c2-retry-key") == 1
    finally:
        verify.close()


def test_c2_compat_replay_remember_delegate(db_session) -> None:
    user = _make_user(db_session, "c2-compat")
    payload = {"title": "兼容"}
    result = {"plan_id": 21}
    assert replay(db_session, "compat-key", user.id, "plan.create", payload, target="task:5") is None
    remember(db_session, "compat-key", user.id, "plan.create", payload, result, target="task:5")
    db_session.commit()
    assert replay(db_session, "compat-key", user.id, "plan.create", payload, target="task:5") == result
    with pytest.raises(AppError) as caught:
        replay(db_session, "compat-key", user.id, "plan.create", {"title": "异"}, target="task:5")
    assert caught.value.code == "MUTATION_KEY_CONFLICT"
    # 同 key 换 target（payload 完全一致）同样必须 409，不得回放旧对象。
    with pytest.raises(AppError) as caught_target:
        replay(db_session, "compat-key", user.id, "plan.create", payload, target="task:6")
    assert caught_target.value.code == "MUTATION_KEY_CONFLICT"


def _short_busy_timeout(engine, milliseconds: int):
    """把后续新连接的 busy_timeout 缩短，返回 (listener, 卸载函数)。

    只改“等多久”，不改异常类型与代码路径：测试仍走真实双连接 + 真实
    ``database is locked``，只是不必每次等满生产配置的 8s。
    """

    from sqlalchemy import event as sa_event

    def apply(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute(f"PRAGMA busy_timeout={milliseconds}")
        cursor.close()

    sa_event.listen(engine, "connect", apply)
    engine.dispose()  # 让池里旧连接退役，新连接才会跑到上面的 listener

    def uninstall() -> None:
        sa_event.remove(engine, "connect", apply)
        engine.dispose()

    return apply, uninstall


def test_c2_lock_wait_returns_in_progress_not_500(db_session, monkeypatch) -> None:
    """R2：对手 claim 已 INSERT 但外层未提交时，锁等待必须落到 409 IN_PROGRESS。

    真实双连接 WAL 复现 Codex 的 8.7s 锁等待路径：A 认领不提交，B 走同一 claim，
    SQLite 抛 ``database is locked``。要求：409 MUTATION_IN_PROGRESS、不空跑第二次
    业务、A 提交后 B 同 key 重试得到 replay。
    """
    from app.core import idempotency

    # 直接证明本次确实走进了锁等待分支（而不是靠“记录已存在”的普通判定）。
    seen: list[str] = []
    original = idempotency._is_lock_contention

    def spy(exc):
        seen.append(str(getattr(exc, "orig", exc)))
        return original(exc)

    monkeypatch.setattr(idempotency, "_is_lock_contention", spy)

    user = _make_user(db_session, "c2-lock-wait")
    payload = {"title": "在途持锁"}
    key = "lock-wait-key"
    scope = (user.id, "plan.create", key)

    holder = _fresh()
    try:
        assert claim(holder, key, user.id, "plan.create", payload).kind == "new"
        # 认领已 INSERT，但既不上报结果也不 commit：模拟真实在途请求持锁。
        assert holder.get(MutationRecord, scope) is not None

        contender = _fresh()
        try:
            # 只缩短本连接等待上限；异常类型与生产 8s 超时完全一致。
            contender.connection().exec_driver_sql("PRAGMA busy_timeout=200")
            with pytest.raises(AppError) as caught:
                claim(contender, key, user.id, "plan.create", payload)
            assert caught.value.code == "MUTATION_IN_PROGRESS"
            assert caught.value.status_code == 409
            contender.rollback()
        finally:
            contender.close()

        # 对手提交后同 key 重试 → replay（第一次结果，不重复业务）。
        finish(holder, key, user.id, "plan.create", payload, {"plan_id": 77})
        holder.commit()
    finally:
        holder.close()

    assert any("database is locked" in text for text in seen), seen

    retry = _fresh()
    try:
        replayed = claim(retry, key, user.id, "plan.create", payload)
        assert replayed.kind == "replay" and replayed.result == {"plan_id": 77}
        retry.rollback()
    finally:
        retry.close()

    verify = _fresh()
    try:
        assert _count(verify, MutationRecord, key=key) == 1
        assert _count(verify, StudyPlan, owner_id=user.id) == 0  # 未空跑第二次业务
    finally:
        verify.close()


def test_c2_lock_wait_over_http_is_409_not_500(client, db_session) -> None:
    """R2 验收面：真实 HTTP 在“对手持锁”时必须 409 MUTATION_IN_PROGRESS，不是 500。"""
    from app.core.db import engine
    from app.study.routes import PlanInput

    user = _make_user(db_session, "c2-lock-http")
    key = "lock-http-key"
    body = {"title": "持锁计划", "daily_minutes": 60}
    # 与路由完全同形：payload 必须取自 PlanInput.model_dump()，指纹才与对手一致。
    payload = PlanInput(**body).model_dump()
    # 先登录：登录自身要写会话行，必须赶在对手持锁之前完成。
    headers = {**_login(client, user.username), "X-Idempotency-Key": key}

    _, uninstall = _short_busy_timeout(engine, 200)
    holder = _fresh()
    try:
        assert claim(holder, key, user.id, "plan.create", payload).kind == "new"
        blocked = client.post(f"{API}/plans", json=body, headers=headers)
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["code"] == "MUTATION_IN_PROGRESS"

        # 对手补结果并提交后（先释放写锁再拆掉短超时），同 key 重试 → 回放第一次结果。
        result = {"plan": {"id": 4242, "title": "持锁计划"}, "tasks": []}
        finish(holder, key, user.id, "plan.create", payload, result)
        holder.commit()
    finally:
        holder.close()
        uninstall()

    retry = client.post(f"{API}/plans", json=body, headers=headers)
    assert retry.status_code == 200, retry.text
    assert retry.json() == result

    verify = _fresh()
    try:
        assert _count(verify, StudyPlan, owner_id=user.id) == 0  # 两侧都没跑业务
        assert _count(verify, MutationRecord, key=key) == 1
    finally:
        verify.close()


def test_c2_lock_wait_non_lock_operational_error_still_raises(db_session, monkeypatch) -> None:
    """R2 边界：非锁类 OperationalError 不得被吞成 409，必须照旧抛出。

    注入点由 ``_inject_insert_fault`` 钉在 SAVEPOINT 建立之后的真实 INSERT flush：
    异常确实进入 claim 的 ``except OperationalError`` 并交给分类器判否，而不是在
    ``begin_nested()`` 拍快照时就提前冒出、绕过被验证的分支。
    """
    user = _make_user(db_session, "c2-nonlock")
    payload = {"title": "非锁错误"}
    injected = OperationalError(
        "INSERT mutation_record", {}, sqlite3.OperationalError("disk I/O error")
    )
    hits = _inject_insert_fault(db_session, monkeypatch, injected)

    with pytest.raises(OperationalError) as caught:
        claim(db_session, "nonlock-key", user.id, "plan.create", payload)
    assert "disk I/O error" in str(caught.value)
    assert caught.value is injected  # identity 原样传出，没有被换成 AppError(409)
    assert hits == [True]  # 注入点确实在 SAVEPOINT 建立之后（走的是 except 分支）
    db_session.rollback()

    verify = _fresh()
    try:
        assert _count(verify, MutationRecord, key="nonlock-key") == 0
    finally:
        verify.close()


def test_c2_lock_marker_classification() -> None:
    """R2 判定只看 DBAPI 原始错误，不匹配用户可控文本。"""
    from app.core.idempotency import _is_lock_contention

    assert _is_lock_contention(OperationalError("stmt", {}, sqlite3.OperationalError("database is locked")))
    assert _is_lock_contention(
        OperationalError("stmt", {}, sqlite3.OperationalError("database table is locked: mutation_record"))
    )
    # 幂等键里出现 "database is locked" 这类文本不得被当成锁冲突。
    assert not _is_lock_contention(
        OperationalError("stmt", {}, sqlite3.OperationalError("UNIQUE constraint failed: mutation_record.key"))
    )
    assert not _is_lock_contention(OperationalError("stmt", {}, sqlite3.OperationalError("no such table: x")))


def _native_sqlite_error(statement: str) -> sqlite3.OperationalError:
    """独立内存库真实执行语句，取回带原生 code/errorname 的 sqlite3.OperationalError。"""
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute(statement)
    except sqlite3.OperationalError as exc:
        return exc
    finally:
        connection.close()
    raise AssertionError(f"语句意外成功，无法取得原生错误：{statement}")


def _native_busy_error() -> sqlite3.OperationalError:
    """真实 WAL 双连接写冲突，取回原生 SQLITE_BUSY（code 5）。

    库文件放在本进程 B01 临时根的文件目录下，不写 ``tmp_path`` 之外的地方。
    """
    path = Path(settings.file_storage_root) / "r5-native-busy.db"
    holder = sqlite3.connect(path, timeout=0.2, isolation_level=None)
    contender = sqlite3.connect(path, timeout=0.2, isolation_level=None)
    try:
        for connection in (holder, contender):
            connection.execute("PRAGMA journal_mode=WAL")
        holder.execute("CREATE TABLE t(x)")
        holder.execute("BEGIN IMMEDIATE")
        holder.execute("INSERT INTO t VALUES (1)")
        try:
            contender.execute("INSERT INTO t VALUES (2)")
        except sqlite3.OperationalError as exc:
            return exc
        raise AssertionError("对手写未阻塞，未取得 SQLITE_BUSY")
    finally:
        holder.close()
        contender.close()


def _native_locked_error() -> sqlite3.OperationalError:
    """真实共享缓存表锁，取回原生 SQLITE_LOCKED（扩展码 262，主码 6）。"""
    uri = f"file:b03-02-r5-native-locked-{uuid.uuid4().hex}?mode=memory&cache=shared"
    holder = sqlite3.connect(uri, uri=True, isolation_level=None)
    contender = sqlite3.connect(uri, uri=True, isolation_level=None)
    try:
        holder.execute("CREATE TABLE t(x)")
        holder.execute("INSERT INTO t VALUES (1)")
        holder.execute("BEGIN")
        holder.execute("SELECT * FROM t").fetchall()
        contender.execute("PRAGMA busy_timeout=200")
        try:
            contender.execute("INSERT INTO t VALUES (2)")
        except sqlite3.OperationalError as exc:
            return exc
        raise AssertionError("共享缓存写未阻塞，未取得 SQLITE_LOCKED")
    finally:
        holder.close()
        contender.close()


def test_c2_lock_classifier_prefers_sqlite_native_code() -> None:
    """R5：SQLite 有原生 code 时只认 SQLITE_BUSY(5)/SQLITE_LOCKED(6)，非锁 code 直接判否。

    Codex 二轮残留：真实 ``no such table: database is locked`` 带 code=1，却因消息里
    出现锁短语被判成锁。修复后分类以原生 code 为准，且不再退回任意子串匹配。
    """
    from app.core.idempotency import _is_lock_contention

    busy = _native_busy_error()
    locked = _native_locked_error()
    assert busy.sqlite_errorcode == 5 and busy.sqlite_errorname == "SQLITE_BUSY"
    assert locked.sqlite_errorcode == 262 and locked.sqlite_errorcode & 0xFF == 6
    assert _is_lock_contention(OperationalError("stmt", {}, busy))
    assert _is_lock_contention(OperationalError("stmt", {}, locked))

    # 真实原生非锁错误：SQLITE_ERROR=1，消息里恰好含锁短语也必须判否。
    for phrase in ("database is locked", "database table is locked", "deadlock detected", "lock timeout"):
        native = _native_sqlite_error(f'SELECT * FROM "{phrase}"')
        assert native.sqlite_errorcode == 1
        assert native.sqlite_errorname == "SQLITE_ERROR"
        assert str(native) == f"no such table: {phrase}"
        assert not _is_lock_contention(OperationalError("stmt", {}, native))


def _inject_insert_fault(db, monkeypatch, injected: OperationalError) -> list[bool]:
    """把故障注入到 claim 真正“插入 MutationRecord”那一次 flush。

    ``db.begin_nested()`` 自身会 flush（为 SAVEPOINT 拍快照），无差别替换 ``flush``
    会让异常在进入 ``try`` 之前抛出，绕过被验证的 ``except OperationalError`` 分支
    ——那样测试通过也只是假通过。这里只在会话确实有待插入的 ``MutationRecord`` 时
    抛，其余 flush 委托原实现；返回命中记录，供断言注入点确实在 try 内。
    """
    original_flush = db.flush
    hits: list[bool] = []

    def faulty_flush(*args, **kwargs):
        if any(isinstance(obj, MutationRecord) for obj in db.new):
            hits.append(True)
            raise injected
        return original_flush(*args, **kwargs)

    monkeypatch.setattr(db, "flush", faulty_flush)
    return hits


def test_c2_native_nonlock_error_through_claim_is_not_409(db_session, monkeypatch) -> None:
    """R5：原生非锁 SQLITE_ERROR（消息含锁短语）必须原样抛出，不得被吞成 409。"""
    user = _make_user(db_session, "c2-native-nonlock")
    payload = {"title": "原生非锁"}
    injected = OperationalError(
        "INSERT mutation_record", {}, _native_sqlite_error('SELECT * FROM "database is locked"')
    )
    hits = _inject_insert_fault(db_session, monkeypatch, injected)

    with pytest.raises(OperationalError) as caught:
        claim(db_session, "native-nonlock-key", user.id, "plan.create", payload)
    assert caught.value is injected  # identity 原样传出，没有被换成 AppError(409)
    assert hits == [True]  # 注入点确实在 SAVEPOINT 建立之后（走的是 except 分支）
    db_session.rollback()

    verify = _fresh()
    try:
        assert _count(verify, MutationRecord, key="native-nonlock-key") == 0
    finally:
        verify.close()


def test_c2_native_busy_and_locked_through_claim_stay_409(db_session, monkeypatch) -> None:
    """R5：真实 BUSY/LOCKED 仍判锁 → 回滚 SAVEPOINT 后 409 MUTATION_IN_PROGRESS。

    BUSY 的端到端真双连接路径由 ``test_c2_lock_wait_returns_in_progress_not_500`` 覆盖；
    这里把两种真实原生锁错误分别注入 ``claim`` 的插入点，确认分类与控制流都没回退。
    """
    user = _make_user(db_session, "c2-native-lock")
    payload = {"title": "原生锁"}
    originals = {"busy": _native_busy_error(), "locked": _native_locked_error()}

    for name, native in originals.items():
        key = f"native-{name}-key"
        injected = OperationalError("INSERT mutation_record", {}, native)
        hits = _inject_insert_fault(db_session, monkeypatch, injected)
        with pytest.raises(AppError) as caught:
            claim(db_session, key, user.id, "plan.create", payload)
        assert caught.value.code == "MUTATION_IN_PROGRESS", name
        assert caught.value.status_code == 409, name
        assert hits == [True], name
        db_session.rollback()

    verify = _fresh()
    try:
        assert _count(verify, MutationRecord, key="native-busy-key") == 0
        assert _count(verify, MutationRecord, key="native-locked-key") == 0
    finally:
        verify.close()


def test_c2_checkin_new_key_on_existing_day_finishes(db_session) -> None:
    """R3：当天已打卡时用新 key 成功返回，必须 finish，同 key 重试稳定回放。"""
    user = _make_user(db_session, "c2-checkin")
    actor = _actor(db_session, user.username)
    from app.study import checkins

    first = checkins.check_in(actor, db_session, "第一次打卡", False, "checkin-first-key")
    db_session.commit()
    assert first["created"] is True

    second_day_key = "checkin-second-key"
    second = checkins.check_in(actor, db_session, "第二次打卡", False, second_day_key)
    db_session.commit()
    assert second["created"] is False
    assert second["checkin"]["id"] == first["checkin"]["id"]

    # 关键断言：该 key 的 claim 行必须已写 result（不为空串），否则重试永久 409。
    record = db_session.get(MutationRecord, (user.id, "checkin.create", second_day_key))
    assert record is not None and record.result_json != ""

    again = checkins.check_in(actor, db_session, "第二次打卡", False, second_day_key)
    db_session.commit()
    assert again == second  # 稳定回放，不重复业务

    verify = _fresh()
    try:
        assert _count(verify, DailyCheckin, user_id=user.id) == 1
        assert _count(verify, MutationRecord, user_id=user.id) == 2
    finally:
        verify.close()


def test_c2_checkin_existing_day_replay_over_http(client, db_session) -> None:
    """R3 的 HTTP 闭环：新 key 首次 200 created=false，同 key 重试仍是 200 而非 409。"""
    user = _make_user(db_session, "c2-checkin-http")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "checkin-http-first"}

    first = client.post(f"{API}/checkins", json={"note": "首次", "share_note": False}, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["created"] is True

    second_headers = {**_login(client, user.username), "X-Idempotency-Key": "checkin-http-second"}
    second = client.post(f"{API}/checkins", json={"note": "再次", "share_note": False}, headers=second_headers)
    assert second.status_code == 200, second.text
    assert second.json()["created"] is False

    retry = client.post(f"{API}/checkins", json={"note": "再次", "share_note": False}, headers=second_headers)
    assert retry.status_code == 200, retry.text
    assert retry.json() == second.json()

    verify = _fresh()
    try:
        assert _count(verify, DailyCheckin, user_id=user.id) == 1
    finally:
        verify.close()


def test_c2_task_update_same_key_different_target_conflict(client, db_session) -> None:
    """R1：同 key 同 body 先 PATCH 任务 A 成功后 PATCH 任务 B → 409，B 版本不变。"""
    user = _make_user(db_session, "c2-swap-target")
    plan, task_a = _seed(db_session, user.id)
    task_b = StudyTask(
        owner_id=user.id, plan_id=plan.id, title="第二个任务",
        scheduled_date=clock.local_date(), estimated_minutes=25, priority="normal",
        status="todo", version=1,
    )
    db_session.add(task_b)
    db_session.commit()
    key = "swap-target-key"
    body = {"title": "同名", "expected_version": 1}
    headers = {**_login(client, user.username), "X-Idempotency-Key": key}

    first = client.patch(f"{API}/tasks/{task_a.id}", json=body, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["id"] == task_a.id and first.json()["version"] == 2

    swapped = client.patch(f"{API}/tasks/{task_b.id}", json=body, headers=headers)
    assert swapped.status_code == 409, swapped.text
    assert swapped.json()["code"] == "MUTATION_KEY_CONFLICT"

    verify = _fresh()
    try:
        persisted_b = verify.get(StudyTask, task_b.id)
        assert persisted_b.version == 1 and persisted_b.title == "第二个任务"  # B 完全没动
    finally:
        verify.close()

    # 同 key 同 target 重放 → 200 首次结果，不重复业务。
    replay_same = client.patch(f"{API}/tasks/{task_a.id}", json=body, headers=headers)
    assert replay_same.status_code == 200, replay_same.text
    assert replay_same.json() == first.json()


def test_c2_task_update_same_key_other_owner_and_missing_target(client, db_session) -> None:
    """R1：同 key 换异 owner 任务或不存在的任务 → 409，不得 200 回放旧对象。"""
    owner = _make_user(db_session, "c2-swap-owner")
    other = _make_user(db_session, "c2-swap-other")
    plan, foreign_task = _seed(db_session, other.id)
    _, own_task = _seed(db_session, owner.id)
    key = "swap-owner-key"
    body = {"title": "同名", "expected_version": 1}
    headers = {**_login(client, owner.username), "X-Idempotency-Key": key}

    first = client.patch(f"{API}/tasks/{own_task.id}", json=body, headers=headers)
    assert first.status_code == 200, first.text

    for target_id in (foreign_task.id, 999999):
        swapped = client.patch(f"{API}/tasks/{target_id}", json=body, headers=headers)
        assert swapped.status_code == 409, swapped.text
        assert swapped.json()["code"] == "MUTATION_KEY_CONFLICT"
        assert "id" not in swapped.json() or swapped.json().get("id") != own_task.id

    # 无 key 时既有语义不变：异 owner / 不存在目标 → 404。
    no_key = _login(client, owner.username)
    assert client.patch(
        f"{API}/tasks/{foreign_task.id}", json=body, headers=no_key
    ).status_code == 404
    assert client.patch(f"{API}/tasks/999999", json=body, headers=no_key).status_code == 404


def test_c2_task_update_refs_record_actual_target(client, db_session) -> None:
    """R1：resource_refs_json 必须记到实际资源，不得再出现 [] 却声称已绑定。"""
    user = _make_user(db_session, "c2-refs-http")
    _, task = _seed(db_session, user.id)
    headers = {**_login(client, user.username), "X-Idempotency-Key": "refs-http-key"}
    response = client.patch(
        f"{API}/tasks/{task.id}", json={"title": "记引用", "expected_version": 1}, headers=headers
    )
    assert response.status_code == 200, response.text

    verify = _fresh()
    try:
        record = verify.get(MutationRecord, (user.id, "task.update", "refs-http-key"))
        assert json.loads(record.resource_refs_json) == [f"task:{task.id}"]
    finally:
        verify.close()


# ---------------------------------------------------------------------------
# c3 全入口 CAS
# ---------------------------------------------------------------------------
def _cas_entries(client, headers, plan_id, task_id, version):
    """五个入口的 (method, url, body) —— 用于缺版本/旧版本参数化。"""
    return [
        ("PATCH", f"{API}/plans/{plan_id}", {"title": "改计划", "expected_version": version}),
        ("PATCH", f"{API}/tasks/{task_id}", {"title": "改任务", "expected_version": version}),
        ("POST", f"{API}/tasks/{task_id}/complete", {"expected_version": version}),
        ("POST", f"{API}/tasks/{task_id}/reopen", {"expected_version": version}),
        ("POST", f"{API}/tasks/{task_id}/archive", {"expected_version": version}),
    ]


@pytest.mark.parametrize("entry_index", [0, 1, 2, 3, 4])
def test_c3_missing_version_400(client, db_session, entry_index) -> None:
    user = _make_user(db_session, f"c3-missing-{entry_index}")
    plan, task = _seed(db_session, user.id)
    headers = _login(client, user.username)
    method, url, body = _cas_entries(client, headers, plan.id, task.id, task.version)[entry_index]
    body.pop("expected_version")
    response = client.request(method, url, json=body, headers=headers)
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "VERSION_REQUIRED"


@pytest.mark.parametrize("entry_index", [0, 1, 2, 3, 4])
def test_c3_stale_version_409(client, db_session, entry_index) -> None:
    user = _make_user(db_session, f"c3-stale-{entry_index}")
    plan, task = _seed(db_session, user.id, task_status="done" if entry_index == 3 else "todo")
    headers = _login(client, user.username)
    method, url, body = _cas_entries(client, headers, plan.id, task.id, task.version)[entry_index]
    body["expected_version"] = task.version + 99
    response = client.request(method, url, json=body, headers=headers)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "VERSION_CONFLICT"


def test_c3_non_integer_version_400(client, db_session) -> None:
    user = _make_user(db_session, "c3-nonint")
    plan, task = _seed(db_session, user.id)
    headers = _login(client, user.username)
    response = client.post(
        f"{API}/tasks/{task.id}/complete", json={"expected_version": "不是整数"}, headers=headers
    )
    assert response.status_code == 400, response.text
    # PATCH 入口同样 400（宽松类型 + 服务层校验，而非 pydantic 422）
    patch = client.patch(
        f"{API}/tasks/{task.id}", json={"title": "x", "expected_version": 1.5}, headers=headers
    )
    assert patch.status_code == 400, patch.text


def test_c3_complete_then_repeat_no_new_event(client, db_session) -> None:
    user = _make_user(db_session, "c3-repeat-complete")
    plan, task = _seed(db_session, user.id)
    headers = _login(client, user.username)
    first = client.post(f"{API}/tasks/{task.id}/complete", json={"expected_version": task.version}, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["created_event"] is True
    new_version = first.json()["task"]["version"]
    assert new_version == task.version + 1

    repeat = client.post(f"{API}/tasks/{task.id}/complete", json={"expected_version": new_version}, headers=headers)
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["created_event"] is False
    assert repeat.json()["task"]["version"] == new_version  # 重复完成不再 +1

    verify = _fresh()
    try:
        assert _count(verify, TaskEvent, task_id=task.id, kind="completed") == 1
    finally:
        verify.close()


def test_c3_reopen_then_repeat_no_new_event(client, db_session) -> None:
    user = _make_user(db_session, "c3-repeat-reopen")
    plan, task = _seed(db_session, user.id, task_status="done")
    headers = _login(client, user.username)
    first = client.post(f"{API}/tasks/{task.id}/reopen", json={"expected_version": task.version}, headers=headers)
    assert first.status_code == 200, first.text
    new_version = first.json()["version"]
    assert new_version == task.version + 1

    repeat = client.post(f"{API}/tasks/{task.id}/reopen", json={"expected_version": new_version}, headers=headers)
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["version"] == new_version  # 非 done 重复 reopen 不再 +1

    verify = _fresh()
    try:
        assert _count(verify, TaskEvent, task_id=task.id, kind="reopened") == 1
    finally:
        verify.close()


def test_c3_dual_connection_cas_one_success_one_409(db_session) -> None:
    user = _make_user(db_session, "c3-cas-race")
    actor = _actor(db_session, user.username)
    plan, task = _seed(db_session, user.id)
    stale = task.version

    conn_a = _fresh()
    try:
        result = study.complete_task(actor, conn_a, task.id, stale)
        assert result["created_event"] is True
        conn_a.commit()
    finally:
        conn_a.close()

    conn_b = _fresh()
    try:
        with pytest.raises(AppError) as caught:
            study.complete_task(actor, conn_b, task.id, stale)
        assert caught.value.code == "VERSION_CONFLICT"
        conn_b.rollback()
    finally:
        conn_b.close()

    verify = _fresh()
    try:
        assert verify.get(StudyTask, task.id).version == stale + 1
        assert _count(verify, TaskEvent, task_id=task.id, kind="completed") == 1
    finally:
        verify.close()


def test_c3_version_increments_no_lost_update(db_session) -> None:
    user = _make_user(db_session, "c3-chain")
    actor = _actor(db_session, user.username)
    plan, task = _seed(db_session, user.id)
    v = task.version
    conn = _fresh()
    try:
        study.update_task(actor, conn, task.id, {"title": "第一次", "expected_version": v})
        conn.commit()
        study.update_task(actor, conn, task.id, {"title": "第二次", "expected_version": v + 1})
        conn.commit()
    finally:
        conn.close()
    verify = _fresh()
    try:
        persisted = verify.get(StudyTask, task.id)
        assert persisted.version == v + 2
        assert persisted.title == "第二次"
    finally:
        verify.close()


def test_c3_archived_plan_create_task_rejected(client, db_session) -> None:
    user = _make_user(db_session, "c3-archived-create")
    plan, task = _seed(db_session, user.id, plan_status="archived")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "c3-arch-create"}
    response = client.post(
        f"{API}/tasks", json={"title": "归档计划下新增", "plan_id": plan.id}, headers=headers
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "PLAN_ARCHIVED"
    verify = _fresh()
    try:
        assert _count(verify, StudyTask, plan_id=plan.id) == 1  # 仅原任务，未新增
    finally:
        verify.close()


@pytest.mark.parametrize("operation", ["update", "complete", "reopen", "archive"])
def test_c3_archived_plan_task_operations_rejected(client, db_session, operation) -> None:
    user = _make_user(db_session, f"c3-arch-{operation}")
    plan, task = _seed(db_session, user.id, plan_status="archived", task_status="done" if operation == "reopen" else "todo")
    headers = _login(client, user.username)
    version = task.version
    if operation == "update":
        response = client.patch(f"{API}/tasks/{task.id}", json={"title": "x", "expected_version": version}, headers=headers)
    else:
        response = client.post(f"{API}/tasks/{task.id}/{operation}", json={"expected_version": version}, headers=headers)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "PLAN_ARCHIVED"
    verify = _fresh()
    try:
        assert verify.get(StudyTask, task.id).version == version  # 未变更
    finally:
        verify.close()


def test_c3_patch_plan_status_whitelist(client, db_session) -> None:
    user = _make_user(db_session, "c3-plan-status")
    plan, task = _seed(db_session, user.id)
    headers = _login(client, user.username)
    ok = client.patch(f"{API}/plans/{plan.id}", json={"status": "archived", "expected_version": plan.version}, headers=headers)
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "archived"
    assert ok.json()["version"] == plan.version + 1
    # 非法 status 不生效（不静默删除/不改状态），版本不变
    bad = client.patch(f"{API}/plans/{plan.id}", json={"status": "deleted", "expected_version": plan.version + 1}, headers=headers)
    assert bad.status_code == 200, bad.text
    assert bad.json()["status"] == "archived"
    verify = _fresh()
    try:
        assert verify.get(StudyPlan, plan.id) is not None  # 未被删除
    finally:
        verify.close()


def test_c3_complete_not_found_for_other_owner(client, db_session) -> None:
    owner = _make_user(db_session, "c3-owner")
    other = _make_user(db_session, "c3-other")
    plan, task = _seed(db_session, owner.id)
    headers = _login(client, other.username)
    response = client.post(f"{API}/tasks/{task.id}/complete", json={"expected_version": task.version}, headers=headers)
    assert response.status_code == 404, response.text


# ---------------------------------------------------------------------------
# c4 / Agent 确认：B03-02 过渡拒绝 → B03-03 旧草案明确拒绝（冻结 §2.4）
# ---------------------------------------------------------------------------
def test_agent_confirm_rejected_without_any_write(client, db_session) -> None:
    """旧式草案（hash 只覆盖 payload）在 B03-03 后必须明确拒绝且零写入。

    B03-02 的过渡错误码 AGENT_CONFIRM_UNAVAILABLE 已移除；本用例保留原意
    （拒绝 + 不落任何行），只把期望错误码更新为冻结规定的 PREVIEW_MISMATCH。
    """
    user = _make_user(db_session, "c4-agent-confirm")
    actor = _actor(db_session, user.username)
    # 播种一个 pending 草案（直接 ORM，模拟 run_agent 产物）。
    run = AgentRun(user_id=user.id, message="制定计划", rounds=1, intent="plan", status="completed")
    db_session.add(run)
    db_session.flush()
    action = AgentAction(
        run_id=run.id, user_id=user.id, action_type="plan.create",
        payload_json=json.dumps({"plan": {"title": "草案"}}), summary="草案", preview_hash="abcd1234",
        status="pending", mutation_key=f"run:{run.id}",
        expires_at=clock.now().replace(tzinfo=None) + timedelta(hours=1),
    )
    db_session.add(action)
    db_session.commit()
    action_id = action.id

    headers = {**_login(client, user.username), "X-Idempotency-Key": "c4-confirm-key"}
    response = client.post(
        f"{API}/agent/actions/{action_id}/confirm", json={"preview_hash": "abcd1234"}, headers=headers
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "PREVIEW_MISMATCH"  # 旧草案 hash 不含新绑定字段
    assert response.json()["code"] != "AGENT_CONFIRM_UNAVAILABLE"  # 过渡错误码已移除

    verify = _fresh()
    try:
        persisted = verify.get(AgentAction, action_id)
        assert persisted.status == "pending"  # 未被改为 executing/succeeded/failed
        assert persisted.result_json in ("{}", "", None)
        assert persisted.confirmed_at is None
        assert _count(verify, AuditLog, actor_id=user.id, action="agent.confirmed") == 0
        assert _count(verify, MutationRecord, user_id=user.id) == 0
        assert _count(verify, StudyPlan, owner_id=user.id) == 0
        assert _count(verify, StudyTask, owner_id=user.id) == 0
        assert _count(verify, TaskEvent, owner_id=user.id) == 0
    finally:
        verify.close()


def test_c4_agent_run_still_works_flush_only(client, db_session) -> None:
    user = _make_user(db_session, "c4-agent-run")
    headers = {**_login(client, user.username), "X-Idempotency-Key": "c4-run-key"}
    response = client.post(f"{API}/agent/runs", json={"message": "帮我制定复习计划"}, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["run"]["status"] == "completed"
    verify = _fresh()
    try:
        assert _count(verify, AgentRun, user_id=user.id) == 1
        assert _count(verify, MutationRecord, key="c4-run-key") == 1
    finally:
        verify.close()