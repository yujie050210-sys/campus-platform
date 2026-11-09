"""学习交流室：消息幂等、事件游标、治理。"""
from __future__ import annotations

import threading
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.service import Actor, audit
from app.core.clock import clock, iso
from app.core.errors import conflict, forbidden, invalid, not_found
from app.db.models import ChatMessage, ChatReport, ChatRestriction, ChatRoom, RoomEvent, User

MAX_TEXT = 2000
RATE_WINDOW_SECONDS = 10
RATE_LIMIT = 5

_room_lock = threading.RLock()
_send_log: dict[tuple[int, int], list[datetime]] = {}


def default_room(db: Session) -> ChatRoom:
    room = db.scalar(select(ChatRoom).order_by(ChatRoom.id))
    if room is None:
        room = ChatRoom(name="学习交流室", description="重庆文理学院学生的学习讨论室（演示环境）")
        db.add(room)
        db.commit()
    return room


def active_restriction(db: Session, user_id: int) -> ChatRestriction | None:
    now = clock.now().replace(tzinfo=None)
    rows = db.scalars(
        select(ChatRestriction).where(ChatRestriction.user_id == user_id, ChatRestriction.revoked_at.is_(None))
    ).all()
    for item in rows:
        if item.until is None or item.until > now:
            return item
    return None


def message_view(db: Session, message: ChatMessage) -> dict:
    sender = db.get(User, message.sender_id)
    reply = db.get(ChatMessage, message.reply_to_id) if message.reply_to_id else None
    return {
        "id": message.id,
        "room_id": message.room_id,
        "room_seq": message.room_seq,
        "sender": {
            "id": message.sender_id,
            "name": sender.display_name if sender else "同学",
            "department": sender.department if sender else "",
        },
        "content": "" if message.hidden else message.content,
        "hidden": message.hidden,
        "hidden_reason": message.hidden_reason if message.hidden else "",
        "reply_to": (
            {
                "id": reply.id,
                "name": (db.get(User, reply.sender_id).display_name if db.get(User, reply.sender_id) else "同学"),
                "content": "" if reply.hidden else reply.content[:80],
                "hidden": reply.hidden,
            }
            if reply
            else None
        ),
        "created_at": iso(message.created_at),
        "client_message_id": message.client_message_id,
    }


def persist_message(
    actor: Actor, db: Session, room_id: int, text: str, reply_to: int | None, client_message_id: str
) -> tuple[dict, bool]:
    room = db.get(ChatRoom, room_id)
    if room is None or not room.is_open:
        raise not_found("讨论室不存在或已关闭")
    content = (text or "").strip()
    if not content:
        raise invalid("消息不能为空")
    if len(content) > MAX_TEXT:
        raise invalid(f"消息最多 {MAX_TEXT} 字")
    restriction = active_restriction(db, actor.user_id)
    if restriction is not None:
        raise forbidden("你已被限制在讨论室发言")

    existing = db.scalar(
        select(ChatMessage).where(
            ChatMessage.sender_id == actor.user_id,
            ChatMessage.room_id == room_id,
            ChatMessage.client_message_id == client_message_id,
        )
    )
    if existing is not None:
        return message_view(db, existing), True

    key = (actor.user_id, room_id)
    now = clock.now()
    attempts = [t for t in _send_log.get(key, []) if (now - t).total_seconds() < RATE_WINDOW_SECONDS]
    if len(attempts) >= RATE_LIMIT:
        raise conflict("发送过于频繁，请稍后再试", "RATE_LIMITED")
    attempts.append(now)
    _send_log[key] = attempts

    with _room_lock:
        room = db.get(ChatRoom, room_id)
        if reply_to:
            parent = db.get(ChatMessage, reply_to)
            if parent is None or parent.room_id != room_id:
                raise invalid("只能引用同一讨论室的消息")
        seq = (db.scalar(select(func.max(ChatMessage.room_seq)).where(ChatMessage.room_id == room_id)) or 0) + 1
        message = ChatMessage(
            room_id=room_id,
            sender_id=actor.user_id,
            client_message_id=client_message_id[:64],
            content=content,
            reply_to_id=reply_to,
            room_seq=seq,
        )
        db.add(message)
        db.flush()
        _append_event(db, room_id, "message.created", message.id)
        room.last_seq = seq
        db.commit()
    return message_view(db, message), False


def _append_event(db: Session, room_id: int, event_type: str, message_id: int | None) -> int:
    seq = (db.scalar(select(func.max(RoomEvent.seq)).where(RoomEvent.room_id == room_id)) or 0) + 1
    db.add(RoomEvent(room_id=room_id, seq=seq, event_type=event_type, message_id=message_id))
    return seq


def event_view(db: Session, event: RoomEvent) -> dict:
    message = db.get(ChatMessage, event.message_id) if event.message_id else None
    return {
        "seq": event.seq,
        "type": event.event_type,
        "created_at": iso(event.created_at),
        "message": message_view(db, message) if message else None,
    }


def list_messages(actor: Actor, db: Session, room_id: int, before_seq: int | None, limit: int = 30) -> dict:
    room = db.get(ChatRoom, room_id)
    if room is None:
        raise not_found("讨论室不存在")
    stmt = select(ChatMessage).where(ChatMessage.room_id == room_id)
    if before_seq:
        stmt = stmt.where(ChatMessage.room_seq < before_seq)
    rows = db.scalars(stmt.order_by(ChatMessage.room_seq.desc()).limit(min(limit, 100))).all()
    items = [message_view(db, m) for m in reversed(rows)]
    return {"items": items, "has_more": len(rows) == min(limit, 100)}


def list_events(actor: Actor, db: Session, room_id: int, after_seq: int, limit: int = 200) -> dict:
    rows = db.scalars(
        select(RoomEvent)
        .where(RoomEvent.room_id == room_id, RoomEvent.seq > after_seq)
        .order_by(RoomEvent.seq)
        .limit(min(limit, 500))
    ).all()
    return {"items": [event_view(db, e) for e in rows], "through_seq": rows[-1].seq if rows else after_seq}


def report_message(actor: Actor, db: Session, message_id: int, reason: str) -> dict:
    message = db.get(ChatMessage, message_id)
    if message is None:
        raise not_found("消息不存在")
    record = ChatReport(message_id=message_id, reporter_id=actor.user_id, reason=(reason or "")[:300])
    db.add(record)
    db.commit()
    return {"ok": True, "report_id": record.id}


def hide_message(actor: Actor, db: Session, message_id: int, reason: str) -> dict:
    message = db.get(ChatMessage, message_id)
    if message is None:
        raise not_found("消息不存在")
    if not message.hidden:
        message.hidden = True
        message.hidden_reason = (reason or "")[:200]
        _append_event(db, message.room_id, "message.hidden", message.id)
        audit(db, actor.user_id, "chat.hide_message", "message", message.id, reason)
        db.commit()
    return {"ok": True, "message": message_view(db, message)}


def restrict_user(actor: Actor, db: Session, user_id: int, reason: str, minutes: int | None) -> dict:
    user = db.get(User, user_id)
    if user is None:
        raise not_found("用户不存在")
    until = None
    if minutes:
        from datetime import timedelta

        until = clock.now().replace(tzinfo=None) + timedelta(minutes=max(1, minutes))
    record = ChatRestriction(
        user_id=user_id, reason=(reason or "")[:300], until=until, created_by=actor.user_id
    )
    db.add(record)
    audit(db, actor.user_id, "chat.restrict", "user", user_id, reason)
    db.commit()
    from app.community.ws import close_user_connections

    close_user_connections(user_id)
    return restriction_view(record, user)


def revoke_restriction(actor: Actor, db: Session, restriction_id: int) -> dict:
    record = db.get(ChatRestriction, restriction_id)
    if record is None:
        raise not_found("限制记录不存在")
    record.revoked_at = clock.now().replace(tzinfo=None)
    audit(db, actor.user_id, "chat.restriction_revoked", "restriction", record.id)
    db.commit()
    return restriction_view(record, db.get(User, record.user_id))


def restriction_view(record: ChatRestriction, user: User | None) -> dict:
    return {
        "id": record.id,
        "user_id": record.user_id,
        "user_name": user.display_name if user else "",
        "reason": record.reason,
        "until": iso(record.until),
        "revoked_at": iso(record.revoked_at),
        "created_at": iso(record.created_at),
    }


def list_reports(db: Session, status: str | None = None) -> list[dict]:
    stmt = select(ChatReport).order_by(ChatReport.created_at.desc())
    if status:
        stmt = stmt.where(ChatReport.status == status)
    rows = db.scalars(stmt.limit(100)).all()
    result = []
    for item in rows:
        message = db.get(ChatMessage, item.message_id)
        reporter = db.get(User, item.reporter_id)
        result.append(
            {
                "id": item.id,
                "message_id": item.message_id,
                "message_preview": ("" if message.hidden else message.content[:120]) if message else "",
                "message_hidden": message.hidden if message else True,
                "reporter": reporter.display_name if reporter else "",
                "reason": item.reason,
                "status": item.status,
                "resolution": item.resolution,
                "created_at": iso(item.created_at),
            }
        )
    return result


def resolve_report(actor: Actor, db: Session, report_id: int, action: str, resolution: str) -> dict:
    record = db.get(ChatReport, report_id)
    if record is None:
        raise not_found("举报不存在")
    if action == "hide":
        hide_message(actor, db, record.message_id, resolution or "举报处理")
    record.status = "resolved"
    record.handler_id = actor.user_id
    record.resolution = resolution[:300]
    audit(db, actor.user_id, "chat.report_resolved", "report", record.id, resolution)
    db.commit()
    return {"ok": True, "status": record.status}
