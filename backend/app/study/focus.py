"""专注会话状态机。

服务端时间是唯一事实；客户端只负责显示时间差。同一用户最多一个活动会话。
B04 收口：三动作必填 expected_version 的 SQL 条件更新、重复 finish 幂等、
失联（休眠/重启）截断结算、时钟回拨显式 409，以及应用层不写全局唯一的
``FocusSession.client_key``（幂等唯一事实来源仍是 MutationRecord 复合键）。
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.auth.service import Actor
from app.core.clock import clock, iso
from app.core.errors import AppError, conflict, invalid, not_found
from app.core.idempotency import remember, replay
from app.db.models import FocusInterval, FocusSession, StudyTask
from app.study.service import _next_sync_seq, _sync_write_guard

FOCUS_PRESETS = (25, 45, 60)
# D4：running 会话超过该秒数没有服务端心跳，视为休眠/重启后的失联。
# 取 3600 秒（60 分钟）而不是更短值：应用没有周期心跳，最长合法预设就是 60 分钟；
# 若取 1800，用户完整跑一个 45/60 分钟会话期间没有任何请求就会被误判失联并截断。
# 触发条件是严格大于，所以 60 分钟会话在恰好 60:00 时仍不会被截断。
FOCUS_STALE_SECONDS = 3600
_focus_guard = threading.RLock()


def _now() -> datetime:
    return clock.now().replace(tzinfo=None)


def _revoke_focus(session, school_id):
    from app.core.redis_bus import get_bus
    try:
        get_bus().focus_revoke(session.id, session.owner_id, school_id or 3442, clock.now().timestamp())
    except Exception:
        pass


def revoke_user_focus(db, user_id, school_id):
    rows=db.scalars(select(FocusSession).where(FocusSession.owner_id==user_id,
        FocusSession.status=='running',FocusSession.deleted_at.is_(None))).all()
    for row in rows:
        _revoke_focus(row,school_id)


def heartbeat(actor, db, session_id, enabled=False):
    from app.auth.service import effective_school_id
    from app.core.redis_bus import get_bus
    from app.db.models import User
    # Serialize DB validation with pause/finish/school update. The Redis Lua check
    # also rejects in-flight heartbeats that were validated before revocation.
    with _focus_guard:
        if db.get_bind().dialect.name=='sqlite':
            _sync_write_guard(db,actor.user_id)
        user=db.scalar(select(User).where(User.id==actor.user_id).with_for_update().execution_options(populate_existing=True))
        session=db.scalar(select(FocusSession).where(FocusSession.id==session_id,
            FocusSession.owner_id==actor.user_id,FocusSession.deleted_at.is_(None)).with_for_update().execution_options(populate_existing=True))
        if session is None: raise not_found("专注会话不存在")
        school_id=(user.school_id or 3442) if user else effective_school_id(actor)
        if user is None or user.status!='active' or school_id!=effective_school_id(actor):
            _revoke_focus(session,effective_school_id(actor))
            return {'ok':True,'active':False,'revoked':True,'degraded':False}
        if not enabled or session.status!='running':
            _revoke_focus(session,school_id)
            return {'ok':True,'active':False,'degraded':False}
        try:
            from app.core.redis_bus import RedisBus
            bus=get_bus()
            active=bus.focus_touch(session.id,actor.user_id,school_id,clock.now().timestamp())
            return {'ok':True,'active':active,'revoked':not active,
                    'degraded':not isinstance(bus,RedisBus) or not bus.pubsub_healthy}
        except Exception:
            return {'ok':True,'active':False,'degraded':True}


def _mark_stale(view: dict, stale_minutes: int | None = None) -> dict:
    """标记本次读取真的触发了失联结算，并给出结算窗口分钟数。"""
    view["stale_truncated"] = True
    view["stale_minutes"] = stale_minutes if stale_minutes is not None else max(60, view.get("target_minutes", 25))
    return view


def _coerce_version(value) -> int:
    """与 study.service._coerce_version 相同的 400 契约，拒绝 bool/浮点/字符串。"""
    if value is None:
        raise AppError("VERSION_REQUIRED", "缺少 expected_version，请刷新后重试", 400)
    if isinstance(value, bool) or not isinstance(value, int):
        raise AppError("VALIDATION_ERROR", "expected_version 必须为整数", 400)
    return value


def _latest_segment(db: Session, session_id: int) -> FocusInterval | None:
    return db.scalar(
        select(FocusInterval)
        .where(FocusInterval.session_id == session_id)
        .order_by(FocusInterval.id.desc())
        .limit(1)
    )


def _segment_gain(segment: FocusInterval | None, at: datetime) -> tuple[int, bool]:
    """返回 (新增秒数, 是否仍是开放区间)。

    D5：时钟回拨绝不再静默丢弃或产出负秒，显式 409 CLOCK_SKEW；仅 at == start_at
    的合法边界按 0 秒关闭。已经关闭过的区间不会二次累加。
    """
    if segment is None:
        return 0, False
    if at < segment.start_at:
        raise conflict("检测到时钟回拨，请校准系统时间后重试", "CLOCK_SKEW")
    if segment.end_at > segment.start_at:
        return 0, False
    if at == segment.start_at:
        return 0, True
    return int((at - segment.start_at).total_seconds()), True


def _live_seconds(session: FocusSession, now: datetime) -> int:
    total = session.accumulated_seconds
    cap = session.target_minutes * 60
    if session.status == "running" and session.last_resumed_at:
        delta = int((now - session.last_resumed_at).total_seconds())
        # 时钟回拨时不能把已有的累计值扣回去；动作入口会单独抛 CLOCK_SKEW。
        if delta > 0:
            total += delta
    return max(0, min(total, cap))


def _is_stale(session: FocusSession, now: datetime) -> bool:
    if session.status != "running" or session.last_resumed_at is None:
        return False
    return now - session.last_resumed_at > timedelta(seconds=max(FOCUS_STALE_SECONDS, session.target_minutes * 60))


def _cas_update(db: Session, session: FocusSession, expected: int, values: dict) -> bool:
    """SQL 条件更新：WHERE id AND owner_id AND version，version=version+1。"""
    stmt = (
        update(FocusSession)
        .where(
            FocusSession.id == session.id,
            FocusSession.owner_id == session.owner_id,
            FocusSession.version == expected,
        )
        .values(version=FocusSession.version + 1, **values)
        .execution_options(synchronize_session=False)
    )
    changed = db.execute(stmt).rowcount == 1
    if changed and values.get("status") in {"paused", "completed", "cancelled"}:
        from app.db.models import User
        user=db.get(User, session.owner_id)
        _revoke_focus(session, user.school_id if user else 3442)
    return changed


def _refresh(db: Session, session: FocusSession) -> None:
    db.expire(session)
    db.refresh(session)


def _cas_conflict(db: Session, session_id: int, owner_id: int) -> None:
    """rowcount==0 时重读区分 404（不存在/非本人）与 409 VERSION_CONFLICT。"""
    db.expire_all()
    current = db.get(FocusSession, session_id)
    if current is None or current.owner_id != owner_id:
        raise not_found("专注会话不存在或已不可访问")
    raise conflict("专注状态已变化，请以服务端状态为准", "VERSION_CONFLICT")


def _closing_values(
    db: Session, session: FocusSession, at: datetime, *, natural: bool
) -> tuple[dict, FocusInterval | None, bool]:
    """计算暂停/结束/自然到期时的账本值；不写任何行。

    只有 running 会话才存在“当前开放区间”。paused 会话的最后一条区间可能因
    暂停与开始发生在同一秒而长度为 0，若仍按时间差累加会把之后的暂停时长误算
    成专注；因此 paused 结束时只采用已结算的 accumulated_seconds。
    """
    segment = _latest_segment(db, session.id) if session.status == "running" else None
    gained, should_close = _segment_gain(segment, at)
    cap = session.target_minutes * 60
    accumulated = min(max(0, session.accumulated_seconds + gained), cap)
    status = "completed" if natural or accumulated >= cap else "cancelled"
    values = {
        "status": status,
        "accumulated_seconds": accumulated,
        "last_resumed_at": None,
        "ended_at": at,
    }
    return values, segment, should_close


def _finish_cas(
    db: Session, session: FocusSession, at: datetime, expected: int, *, natural: bool
) -> bool:
    values, segment, should_close = _closing_values(db, session, at, natural=natural)
    values["sync_seq"] = _next_sync_seq(db, session.owner_id)[0]
    if not _cas_update(db, session, expected, values):
        return False
    if should_close and segment is not None:
        segment.end_at = at
    db.flush()
    _refresh(db, session)
    return True


def _settle_if_stale(db: Session, session: FocusSession, now: datetime | None = None) -> bool:
    """D4：超过 FOCUS_STALE_SECONDS 的 running 会话原子截断结算。

    截断点是 last_resumed_at + FOCUS_STALE_SECONDS（不是 now），所以不会把休眠时长
    算成有效专注。CAS 成功后才修改区间，重复调用因 status 已结束而直接返回 False。
    """
    now = now or _now()
    if not _is_stale(session, now):
        return False
    _sync_write_guard(db, session.owner_id)
    _refresh(db, session)
    if session.deleted_at is not None or not _is_stale(session, now):
        return False
    cutoff = session.last_resumed_at + timedelta(seconds=max(FOCUS_STALE_SECONDS, session.target_minutes * 60))
    values, segment, should_close = _closing_values(db, session, cutoff, natural=False)
    values["sync_seq"] = _next_sync_seq(db, session.owner_id)[0]
    if not _cas_update(db, session, session.version, values):
        # 另一个连接已经推进版本/结束会话：刷新后按当前状态返回，不二次结算。
        db.expire_all()
        current = db.get(FocusSession, session.id)
        if current is not None:
            _refresh(db, session)
        return False
    if should_close and segment is not None:
        segment.end_at = cutoff
    db.flush()
    _refresh(db, session)
    return True


def snapshot(db: Session, session: FocusSession | None) -> dict | None:
    if session is None:
        return None
    now = _now()
    stale_truncated = _settle_if_stale(db, session, now)
    live = _live_seconds(session, now)
    cap = session.target_minutes * 60
    task = db.get(StudyTask, session.task_id) if session.task_id else None
    result = {
        "id": session.id,
        "client_uuid": session.client_uuid,
        "status": session.status,
        "target_minutes": session.target_minutes,
        "accumulated_seconds": live,
        "remaining_seconds": max(0, cap - live),
        "progress": round(live / cap, 4) if cap else 0,
        "server_now": iso(clock.now()),
        "started_at": iso(session.started_at),
        "last_resumed_at": iso(session.last_resumed_at),
        "ended_at": iso(session.ended_at),
        "version": session.version,
        "task": {"id": task.id, "title": task.title} if task and task.deleted_at is None else None,
    }
    if stale_truncated:
        _mark_stale(result)
    return result


def _active(db: Session, user_id: int) -> FocusSession | None:
    return db.scalar(
        select(FocusSession)
        .where(FocusSession.owner_id == user_id, FocusSession.deleted_at.is_(None), FocusSession.status.in_(("running", "paused")))
        .order_by(FocusSession.id.desc())
    )


def _auto_finish_if_due(db: Session, session: FocusSession) -> bool:
    if session.status == "running" and _live_seconds(session, _now()) >= session.target_minutes * 60:
        _sync_write_guard(db, session.owner_id)
        _refresh(db, session)
        if session.deleted_at is not None or session.status != "running" or _live_seconds(session, _now()) < session.target_minutes * 60:
            return False
        return _finish_cas(db, session, _now(), session.version, natural=True)
    return False


def start_focus(
    actor: Actor, db: Session, duration_minutes: int, task_id: int | None, key: str | None
) -> dict:
    payload = {"duration_minutes": duration_minutes, "task_id": task_id}
    _validate_duration(duration_minutes)
    with _focus_guard:
        _sync_write_guard(db, actor.user_id)
        cached = replay(db, key, actor.user_id, "focus.start", payload)
        if cached:
            return cached
        stale_settled = False
        stale_minutes = 60
        current = _active(db, actor.user_id)
        if current is not None:
            stale_minutes = max(60, current.target_minutes)
            stale_settled = _settle_if_stale(db, current)
            if not stale_settled:
                _auto_finish_if_due(db, current)
            db.flush()
            if current.status in {"running", "paused"}:
                raise conflict("已有一个进行中的专注会话", "FOCUS_ACTIVE_EXISTS")
            db.flush()
        if task_id:
            task = db.get(StudyTask, task_id)
            if task is None or task.owner_id != actor.user_id or task.deleted_at is not None:
                raise not_found("关联任务不存在")
        now = _now()
        session = FocusSession(
            client_uuid=str(uuid4()), sync_seq=_next_sync_seq(db, actor.user_id)[0],
            owner_id=actor.user_id,
            task_id=task_id,
            status="running",
            target_minutes=duration_minutes,
            started_at=now,
            last_resumed_at=now,
            accumulated_seconds=0,
            version=1,
            # B04 D1：列上仍保留全局 UNIQUE，但应用层不再写 client_key。
            # 幂等作用域由 MutationRecord (user_id, action, key) 承担，跨用户同 key
            # 各自成功；写非空 key 会把复合幂等回退成跨用户全局唯一并导致 500。
            client_key=None,
        )
        db.add(session)
        db.flush()
        db.add(FocusInterval(session_id=session.id, owner_id=actor.user_id, start_at=now, end_at=now))
        db.flush()
        result = snapshot(db, session)
        if stale_settled and result is not None:
            # 本次请求确实结算了上一个失联会话；只加可选字段，不改既有形状。
            _mark_stale(result, stale_minutes)
        remember(db, key, actor.user_id, "focus.start", payload, result or {})
        db.flush()
        return result or {}


def _validate_duration(value) -> None:
    if type(value) is not int or not 1 <= value <= 180:
        raise invalid("专注时长需为 1–180 分钟的整数")


def log_manual_focus(actor: Actor, db: Session, payload: dict, key: str | None) -> dict:
    duration = payload.get("duration_minutes")
    _validate_duration(duration)
    raw_end = payload.get("ended_at")
    try:
        ended = datetime.fromisoformat(raw_end.replace("Z", "+00:00"))
        if ended.tzinfo is None or ended.utcoffset() is None:
            raise ValueError
        ended = ended.astimezone(timezone.utc).replace(tzinfo=None)
    except (AttributeError, ValueError, TypeError, OverflowError) as exc:
        raise invalid("结束时间必须为带时区的 ISO 时间") from exc
    if ended > _now() + timedelta(seconds=60):
        raise invalid("不能补记未来的专注")
    started = ended - timedelta(minutes=duration)
    with _focus_guard:
        _sync_write_guard(db, actor.user_id)
        cached = replay(db, key, actor.user_id, "focus.manual", payload)
        if cached:
            return cached
        task_id = payload.get("task_id")
        if task_id is not None:
            task = db.get(StudyTask, task_id)
            if task is None or task.owner_id != actor.user_id or task.deleted_at is not None:
                raise not_found("关联任务不存在")
        overlap = db.scalar(select(FocusInterval.id).join(FocusSession, FocusSession.id == FocusInterval.session_id).where(
            FocusSession.owner_id == actor.user_id, FocusSession.deleted_at.is_(None),
            FocusInterval.start_at < ended, FocusInterval.end_at > started,
            FocusInterval.end_at > FocusInterval.start_at,
        ).limit(1))
        if overlap is not None:
            raise conflict("补记时间与既有专注重叠", "FOCUS_INTERVAL_OVERLAP")
        session = FocusSession(owner_id=actor.user_id, client_uuid=str(uuid4()), task_id=task_id,
                               target_minutes=duration, started_at=started, ended_at=ended,
                               last_resumed_at=None, status="completed", accumulated_seconds=duration * 60,
                               version=1, sync_seq=_next_sync_seq(db, actor.user_id)[0])
        db.add(session)
        db.flush()
        db.add(FocusInterval(session_id=session.id, owner_id=actor.user_id, start_at=started, end_at=ended))
        db.flush()
        result = snapshot(db, session) or {}
        remember(db, key, actor.user_id, "focus.manual", payload, result)
        db.flush()
        return result


def transition(actor: Actor, db: Session, session_id: int, action: str, expected_version: int | None) -> dict:
    expected = _coerce_version(expected_version)
    with _focus_guard:
        _sync_write_guard(db, actor.user_id)
        session = db.get(FocusSession, session_id)
        if session is None or session.owner_id != actor.user_id or session.deleted_at is not None:
            raise not_found("专注会话不存在或已不可访问")

        now = _now()
        if _is_stale(session, now):
            if expected != session.version:
                raise conflict("专注状态已变化，请以服务端状态为准", "VERSION_CONFLICT")
            if _settle_if_stale(db, session, now):
                result = _mark_stale(snapshot(db, session) or {})
                db.flush()
                return result

        if expected != session.version:
            raise conflict("专注状态已变化，请以服务端状态为准", "VERSION_CONFLICT")

        if action == "pause":
            if session.status != "running":
                raise conflict("只有进行中的专注可以暂停", "INVALID_STATE")
            values, segment, should_close = _closing_values(db, session, now, natural=False)
            # 暂停只改状态与累计，不写 ended_at；D3 的结束会计入 ended_at。
            values = {
                "status": "paused",
                "accumulated_seconds": values["accumulated_seconds"],
                "last_resumed_at": None,
                "sync_seq": _next_sync_seq(db, actor.user_id)[0],
            }
            if not _cas_update(db, session, expected, values):
                _cas_conflict(db, session_id, actor.user_id)
            if should_close and segment is not None:
                segment.end_at = now
            db.flush()
            _refresh(db, session)
        elif action == "resume":
            if session.status != "paused":
                raise conflict("只有暂停中的专注可以继续", "INVALID_STATE")
            values = {"status": "running", "last_resumed_at": now,
                      "sync_seq": _next_sync_seq(db, actor.user_id)[0]}
            if not _cas_update(db, session, expected, values):
                _cas_conflict(db, session_id, actor.user_id)
            db.add(FocusInterval(session_id=session.id, owner_id=actor.user_id, start_at=now, end_at=now))
            db.flush()
            _refresh(db, session)
        elif action == "finish":
            if session.status not in {"running", "paused"}:
                # 重复 finish（版本匹配）：200 当前视图，不推进版本、不新增区间。
                return snapshot(db, session) or {}
            if not _finish_cas(db, session, now, expected, natural=False):
                _cas_conflict(db, session_id, actor.user_id)
        else:
            raise invalid("未知的专注操作")

        result = snapshot(db, session) or {}
        db.flush()
        return result


def current_focus(actor: Actor, db: Session) -> dict | None:
    with _focus_guard:
        session = _active(db, actor.user_id)
        if session is None:
            return None
        view = snapshot(db, session)
        if view is not None and view.get("stale_truncated"):
            # 失联结算后的视图返回给路由层，用于提交并给前端一次提示；路由会把
            # 已结束会话规范化为 session=null，避免 TodayPage 当进行中展示。
            return view
        if session.status == "running" and _live_seconds(session, _now()) >= session.target_minutes * 60:
            _auto_finish_if_due(db, session)
            db.flush()
            return None
        return view


def list_sessions(actor: Actor, db: Session, limit: int = 20) -> list[dict]:
    sessions = db.scalars(
        select(FocusSession)
        .where(FocusSession.owner_id == actor.user_id, FocusSession.deleted_at.is_(None))
        .order_by(FocusSession.started_at.desc())
        .limit(limit)
    ).all()
    return [snapshot(db, s) or {} for s in sessions]
