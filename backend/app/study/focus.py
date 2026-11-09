"""专注会话状态机。

服务端时间是唯一事实；客户端只负责显示时间差。同一用户最多一个活动会话。
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.service import Actor
from app.core.clock import clock, iso
from app.core.errors import conflict, invalid, not_found
from app.core.idempotency import remember, replay
from app.db.models import FocusInterval, FocusSession, StudyTask

FOCUS_PRESETS = (25, 45, 60)
_focus_guard = threading.RLock()


def _now() -> datetime:
    return clock.now().replace(tzinfo=None)


def _close_open_segment(db: Session, session: FocusSession, at: datetime) -> int:
    """关闭最后一个区间并返回新增秒数。"""
    segment = db.scalar(
        select(FocusInterval)
        .where(FocusInterval.session_id == session.id)
        .order_by(FocusInterval.id.desc())
    )
    if segment is None:
        return 0
    if segment.end_at >= at:
        return 0
    segment.end_at = at
    return int((at - segment.start_at).total_seconds())


def _live_seconds(session: FocusSession, now: datetime) -> int:
    total = session.accumulated_seconds
    cap = session.target_minutes * 60
    if session.status == "running" and session.last_resumed_at:
        total += int((now - session.last_resumed_at).total_seconds())
    return max(0, min(total, cap))


def snapshot(db: Session, session: FocusSession | None) -> dict | None:
    if session is None:
        return None
    now = _now()
    live = _live_seconds(session, now)
    cap = session.target_minutes * 60
    task = db.get(StudyTask, session.task_id) if session.task_id else None
    return {
        "id": session.id,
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
        "task": {"id": task.id, "title": task.title} if task else None,
    }


def _active(db: Session, user_id: int) -> FocusSession | None:
    return db.scalar(
        select(FocusSession)
        .where(FocusSession.owner_id == user_id, FocusSession.status.in_(("running", "paused")))
        .order_by(FocusSession.id.desc())
    )


def _auto_finish_if_due(db: Session, session: FocusSession) -> None:
    if session.status == "running" and _live_seconds(session, _now()) >= session.target_minutes * 60:
        _finish(db, session, natural=True)
        session.version += 1


def _finish(db: Session, session: FocusSession, natural: bool) -> None:
    now = _now()
    gained = _close_open_segment(db, session, now)
    session.accumulated_seconds = min(session.accumulated_seconds + gained, session.target_minutes * 60)
    session.ended_at = now
    session.last_resumed_at = None
    session.status = "completed" if natural or session.accumulated_seconds >= session.target_minutes * 60 else "cancelled"


def start_focus(
    actor: Actor, db: Session, duration_minutes: int, task_id: int | None, key: str | None
) -> dict:
    payload = {"duration_minutes": duration_minutes, "task_id": task_id}
    cached = replay(db, key, actor.user_id, "focus.start", payload)
    if cached:
        return cached
    if duration_minutes not in FOCUS_PRESETS:
        raise invalid("专注时长仅支持 25、45、60 分钟")
    with _focus_guard:
        current = _active(db, actor.user_id)
        if current is not None:
            _auto_finish_if_due(db, current)
            db.flush()
            if current.status in {"running", "paused"}:
                raise conflict("已有一个进行中的专注会话", "FOCUS_ACTIVE_EXISTS")
            db.commit()
        if task_id:
            task = db.get(StudyTask, task_id)
            if task is None or task.owner_id != actor.user_id:
                raise not_found("关联任务不存在")
        now = _now()
        session = FocusSession(
            owner_id=actor.user_id,
            task_id=task_id,
            status="running",
            target_minutes=duration_minutes,
            started_at=now,
            last_resumed_at=now,
            accumulated_seconds=0,
            version=1,
            client_key=key,
        )
        db.add(session)
        db.flush()
        db.add(FocusInterval(session_id=session.id, owner_id=actor.user_id, start_at=now, end_at=now))
        db.flush()
        result = snapshot(db, session)
        remember(db, key, actor.user_id, "focus.start", payload, result or {})
        db.commit()
        return result or {}


def transition(actor: Actor, db: Session, session_id: int, action: str, expected_version: int | None) -> dict:
    session = db.get(FocusSession, session_id)
    if session is None or session.owner_id != actor.user_id:
        raise not_found("专注会话不存在或已不可访问")
    if expected_version is not None and int(expected_version) != session.version:
        raise conflict("专注状态已变化，请以服务端状态为准", "VERSION_CONFLICT")

    now = _now()
    if action == "pause":
        if session.status != "running":
            raise conflict("只有进行中的专注可以暂停", "INVALID_STATE")
        gained = _close_open_segment(db, session, now)
        session.accumulated_seconds = min(session.accumulated_seconds + gained, session.target_minutes * 60)
        session.status = "paused"
        session.last_resumed_at = None
    elif action == "resume":
        if session.status != "paused":
            raise conflict("只有暂停中的专注可以继续", "INVALID_STATE")
        session.status = "running"
        session.last_resumed_at = now
        db.add(FocusInterval(session_id=session.id, owner_id=actor.user_id, start_at=now, end_at=now))
    elif action == "finish":
        if session.status not in {"running", "paused"}:
            return snapshot(db, session) or {}
        _finish(db, session, natural=False)
    else:
        raise invalid("未知的专注操作")

    session.version += 1
    result = snapshot(db, session)
    db.commit()
    return result or {}


def current_focus(actor: Actor, db: Session) -> dict | None:
    with _focus_guard:
        session = _active(db, actor.user_id)
        if session is None:
            return None
        if session.status == "running" and _live_seconds(session, _now()) >= session.target_minutes * 60:
            _finish(db, session, natural=True)
            session.version += 1
            db.commit()
            return None
        return snapshot(db, session)


def list_sessions(actor: Actor, db: Session, limit: int = 20) -> list[dict]:
    sessions = db.scalars(
        select(FocusSession)
        .where(FocusSession.owner_id == actor.user_id)
        .order_by(FocusSession.started_at.desc())
        .limit(limit)
    ).all()
    return [snapshot(db, s) or {} for s in sessions]
