"""学习交流室：消息幂等、事件游标、治理。"""
from __future__ import annotations

import threading
from datetime import datetime

from sqlalchemy import func, select, update, or_, and_
from sqlalchemy.exc import IntegrityError
from uuid import uuid4
from contextlib import nullcontext
from sqlalchemy.orm import Session

from app.auth.service import Actor, audit, effective_school_id
from app.core.clock import clock, iso
from app.core.errors import AppError, conflict, forbidden, invalid, not_found
from app.db.models import ChatMessage, ChatReport, ChatRestriction, ChatRoom, RoomEvent, User, FeedShare, DailyCheckin
from app.notifications.service import insert_notification

MAX_TEXT = 2000
RATE_WINDOW_SECONDS = 10
RATE_LIMIT = 5

_room_lock = threading.RLock()
class _SendLog:
    """Compatibility cleanup hook for the bounded MemoryBus limiter."""
    def clear(self):
        from app.core.redis_bus import get_bus
        get_bus().reset_chat()


_send_log = _SendLog()


def accessible_rooms(actor):
    return and_(ChatRoom.is_open.is_(True), or_(
        and_(ChatRoom.school_id == effective_school_id(actor), ChatRoom.room_kind.in_(("campus", "campus_feed"))),
        and_(ChatRoom.school_id.is_(None), ChatRoom.room_kind.in_(("national", "national_feed")))))


def ensure_community_rooms(db: Session, school_id: int | None = None) -> list[ChatRoom]:
    effective = school_id or 3442
    specs = [("campus",effective,"学习交流室","重庆文理学院学生的学习讨论室（演示环境）"),
             ("campus_feed",effective,"本校打卡动态","同校同学主动分享的学习打卡"),
             ("national",None,"全国公共交流室","全国同学的学习交流"),
             ("national_feed",None,"全国打卡动态","全国同学主动分享的学习打卡")]
    result=[]
    with _room_lock if db.bind.dialect.name == "sqlite" else nullcontext():
        with db.no_autoflush:
            existing=db.execute(select(ChatRoom,ChatRoom.room_kind,ChatRoom.school_id).where(or_(*(
                and_(ChatRoom.room_kind==kind,ChatRoom.school_id==school)
                for kind,school,_,_ in specs))).order_by(ChatRoom.id)).all()
        by_scope={}
        for room,persisted_kind,persisted_school in existing:
            by_scope.setdefault((persisted_kind,persisted_school),room)
        if all((kind,school) in by_scope for kind,school,_,_ in specs):
            return [by_scope[(kind,school)] for kind,school,_,_ in specs]
        for kind,school,name,description in specs:
            predicate = (ChatRoom.room_kind == kind, ChatRoom.school_id == school)
            room=db.scalar(select(ChatRoom).where(*predicate).order_by(ChatRoom.id))
            if room is None:
                try:
                    with db.begin_nested():
                        room=ChatRoom(name=name,description=description,school_id=school,room_kind=kind)
                        db.add(room)
                        db.flush()
                except IntegrityError:
                    room=db.scalar(select(ChatRoom).where(*predicate))
            result.append(room)
        db.commit()
    return result


def default_room(db: Session, school_id: int | None = None) -> ChatRoom:
    return ensure_community_rooms(db, school_id)[0]


def _accessible_room(actor: Actor, db: Session, room_id: int) -> ChatRoom:
    room=db.scalar(select(ChatRoom).where(ChatRoom.id == room_id, accessible_rooms(actor)))
    if room is None:
        raise not_found("讨论室不存在或已关闭")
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


def _project_sender(room, message, feed_share, viewer_id, sender=None):
    anonymous=feed_share is not None and feed_share.anonymous
    if anonymous:
        return {"id":0,"name":"某位自习同学","department":""}
    return {"id":message.sender_id,"name":sender.display_name if sender else "同学",
            "department":"" if room and room.room_kind.startswith("national") else (sender.department if sender else "")}


def message_view(db: Session, message: ChatMessage, viewer_id: int | None = None) -> dict:
    room=db.get(ChatRoom,message.room_id)
    share=db.scalar(select(FeedShare).where(FeedShare.message_id == message.id))
    sender=db.get(User,message.sender_id)
    reply=db.get(ChatMessage,message.reply_to_id) if message.reply_to_id else None
    reply_sender=db.get(User,reply.sender_id) if reply else None
    result={"id":message.id,"room_id":message.room_id,"room_seq":message.room_seq,
        "sender":_project_sender(room,message,share,viewer_id,sender),
        "content":"" if message.hidden else message.content,"hidden":message.hidden,
        "hidden_reason":message.hidden_reason if message.hidden else "",
        "reply_to":({"id":reply.id,"name":reply_sender.display_name if reply_sender else "同学",
                    "content":"" if reply.hidden else reply.content[:80],"hidden":reply.hidden} if reply else None),
        "created_at":iso(message.created_at),"client_message_id":message.client_message_id}
    if share is not None:
        result.update(is_self=viewer_id == share.owner_id,
                      checkin_id=share.checkin_id if viewer_id == share.owner_id else None,
                      share_version=share.share_version)
        if viewer_id == share.owner_id:
            result['scope']=share.scope
    return result


def _next_seq(db, room_id):
    return db.execute(update(ChatRoom).where(ChatRoom.id == room_id).values(
        last_seq=ChatRoom.last_seq+1).returning(ChatRoom.last_seq).execution_options(synchronize_session="fetch")).scalar_one()


def _append_event(db: Session, room_id: int, event_type: str, message_id: int | None, seq=None) -> int:
    seq=_next_seq(db,room_id) if seq is None else seq
    db.add(RoomEvent(room_id=room_id,seq=seq,event_type=event_type,message_id=message_id))
    return seq


def _notify(room_id, seq, event_type, message_id):
    # Only called after successful COMMIT, containing identifiers rather than identity projections.
    from app.community.ws import notify_room_event
    notify_room_event(room_id,seq,event_type,message_id)


def persist_message(actor: Actor, db: Session, room_id: int, text: str, reply_to: int | None,
                    client_message_id: str, *, allow_feed=False, feed=None) -> tuple[dict,bool]:
    room=_accessible_room(actor,db,room_id)
    is_feed=room.room_kind.endswith("_feed")
    if is_feed and reply_to is not None:
        raise AppError("INVALID_ACTION","打卡动态不支持回复",400)
    if is_feed and not allow_feed:
        raise forbidden("打卡动态仅支持通过打卡分享入口发布")
    if active_restriction(db,actor.user_id) is not None:
        raise forbidden("你已被限制在讨论室发言")
    content=(text or "").strip()
    maximum=300 if is_feed else MAX_TEXT
    if not content or len(content)>maximum:
        raise invalid(f"消息不能为空且最多 {maximum} 字")
    predicate=(ChatMessage.sender_id==actor.user_id,ChatMessage.room_id==room_id,
               ChatMessage.client_message_id==client_message_id)
    existing=db.scalar(select(ChatMessage).where(*predicate))
    if existing is not None:
        return message_view(db,existing,actor.user_id),True
    from app.core.redis_bus import get_bus
    if not get_bus().chat_accept(actor.user_id,room_id,clock.now().timestamp()):
        raise conflict("发送过于频繁，请稍后再试","RATE_LIMITED")
    parent=db.get(ChatMessage,reply_to) if reply_to else None
    if reply_to and (parent is None or parent.room_id != room_id):
        raise invalid("只能引用同一讨论室的消息")
    with _room_lock if db.bind.dialect.name == "sqlite" else nullcontext():
        try:
            seq=_next_seq(db,room_id)
            # The authority UPDATE also serializes feed version/idempotency decisions on PG.
            if feed is not None:
                active=_active_share(db,actor.user_id,feed["checkin_id"],feed["scope"])
                if active is not None:
                    db.rollback()
                    return message_view(db,db.get(ChatMessage,active.message_id),actor.user_id),True
            message=ChatMessage(room_id=room_id,sender_id=actor.user_id,client_message_id=client_message_id,
                                content=content,reply_to_id=reply_to,room_seq=seq)
            db.add(message)
            db.flush()
            if feed is not None:
                version=(db.scalar(select(func.max(FeedShare.share_version)).where(
                    FeedShare.owner_id==actor.user_id,FeedShare.checkin_id==feed["checkin_id"],FeedShare.scope==feed["scope"])) or 0)+1
                db.add(FeedShare(message_id=message.id,owner_id=actor.user_id,share_version=version,**feed))
            _append_event(db,room_id,"message.created",message.id,seq)
            if parent is not None and parent.sender_id != actor.user_id:
                recipient=db.get(User,parent.sender_id)
                if recipient and recipient.role=="student":
                    insert_notification(db,recipient.id,"community_reply",f"community_reply:msg:{message.id}",
                        "收到新的社区回复",body=content,link_path="/community",meta={"room_id":room_id,"message_id":message.id})
            db.commit()
        except IntegrityError:
            db.rollback()
            existing=db.scalar(select(ChatMessage).where(*predicate))
            if existing is None and feed is not None:
                active=_active_share(db,actor.user_id,feed["checkin_id"],feed["scope"])
                existing=db.get(ChatMessage,active.message_id) if active else None
            if existing is None: raise
            return message_view(db,existing,actor.user_id),True
    _notify(room_id,seq,"message.created",message.id)
    return message_view(db,message,actor.user_id),False


def event_view(db: Session, event: RoomEvent, viewer_id: int | None = None) -> dict:
    message=db.get(ChatMessage,event.message_id) if event.message_id else None
    return {"seq":event.seq,"type":event.event_type,"created_at":iso(event.created_at),
            "message":message_view(db,message,viewer_id) if message else None}


def list_messages(actor: Actor, db: Session, room_id: int, before_seq: int | None, limit: int = 30) -> dict:
    _accessible_room(actor, db, room_id)
    stmt = select(ChatMessage).where(ChatMessage.room_id == room_id)
    if before_seq:
        stmt = stmt.where(ChatMessage.room_seq < before_seq)
    rows = db.scalars(stmt.order_by(ChatMessage.room_seq.desc()).limit(min(limit, 100))).all()
    items = [message_view(db, m, actor.user_id) for m in reversed(rows)]
    return {"items": items, "has_more": len(rows) == min(limit, 100)}


def list_events(actor: Actor, db: Session, room_id: int, after_seq: int, limit: int = 200) -> dict:
    _accessible_room(actor, db, room_id)
    rows = db.scalars(
        select(RoomEvent)
        .where(RoomEvent.room_id == room_id, RoomEvent.seq > after_seq)
        .order_by(RoomEvent.seq)
        .limit(min(limit, 500) + 1)
    ).all()
    has_more=len(rows)>limit
    rows=rows[:limit]
    return {"items":[event_view(db,e,actor.user_id) for e in rows],"through_seq":rows[-1].seq if rows else after_seq,"has_more":has_more}


def report_message(actor: Actor, db: Session, message_id: int, reason: str) -> dict:
    message = db.get(ChatMessage, message_id)
    if message is None:
        raise not_found("消息不存在")
    _accessible_room(actor, db, message.room_id)
    record = ChatReport(message_id=message_id, reporter_id=actor.user_id, reason=(reason or "")[:300])
    db.add(record)
    db.commit()
    return {"ok": True, "report_id": record.id}


def _hide(db, message, reason, *, retracted=False):
    if message.hidden: return None
    seq=_next_seq(db,message.room_id)
    message.hidden=True
    message.hidden_reason=(reason or "")[:200]
    share=db.scalar(select(FeedShare).where(FeedShare.message_id==message.id))
    if share:
        if retracted: share.retracted_at=clock.now().replace(tzinfo=None)
        else: share.hidden_at=clock.now().replace(tzinfo=None)
    _append_event(db,message.room_id,"message.hidden",message.id,seq)
    return (message.room_id,seq,"message.hidden",message.id)


def hide_message(actor: Actor, db: Session, message_id: int, reason: str) -> dict:
    message=db.get(ChatMessage,message_id)
    if message is None: raise not_found("消息不存在")
    with _room_lock if db.bind.dialect.name=="sqlite" else nullcontext():
        event=_hide(db,message,reason)
        if event:
            audit(db,actor.user_id,"chat.hide_message","message",message.id,reason)
            db.commit()
    if event: _notify(*event)
    return {"ok":True,"message":message_view(db,message,actor.user_id)}


def _active_share(db, owner_id, checkin_id, scope):
    return db.scalar(select(FeedShare).where(FeedShare.owner_id==owner_id,FeedShare.checkin_id==checkin_id,
        FeedShare.scope==scope,FeedShare.retracted_at.is_(None),FeedShare.hidden_at.is_(None)))


def share_checkin(actor,db,checkin_id,scope,share_text=None,anonymous=False):
    if scope not in {"campus","national"}: raise invalid("未知分享范围")
    checkin=db.get(DailyCheckin,checkin_id)
    if checkin is None or checkin.user_id!=actor.user_id or checkin.deleted_at is not None:
        raise not_found("打卡不存在")
    if active_restriction(db,actor.user_id): raise forbidden("你已被限制在讨论室发言")
    rooms=ensure_community_rooms(db,effective_school_id(actor))
    active=_active_share(db,actor.user_id,checkin_id,scope)
    if active:
        return {"message":message_view(db,db.get(ChatMessage,active.message_id),actor.user_id),"replayed":True}
    room=next(r for r in rooms if r.room_kind==scope+"_feed")
    content=share_text if share_text is not None else "今天完成了学习打卡，一起加油！"
    view,replayed=persist_message(actor,db,room.id,content,None,"feed:"+uuid4().hex,
        allow_feed=True,feed={"checkin_id":checkin_id,"scope":scope,"anonymous":anonymous})
    return {"message":view,"replayed":replayed}


def retract_checkin(actor,db,checkin_id,scope):
    share=_active_share(db,actor.user_id,checkin_id,scope)
    if share is None: return {"ok":True}
    with _room_lock if db.bind.dialect.name=="sqlite" else nullcontext():
        event=_hide(db,db.get(ChatMessage,share.message_id),"author_retracted",retracted=True)
        db.commit()
    if event: _notify(*event)
    return {"ok":True}


def retract_study_shares(db,user_id):
    events=[]
    shares=db.scalars(select(FeedShare).where(FeedShare.owner_id==user_id,FeedShare.retracted_at.is_(None))).all()
    for share in shares:
        message=db.get(ChatMessage,share.message_id)
        event=_hide(db,message,"privacy_deleted",retracted=True) if message else None
        share.retracted_at=clock.now().replace(tzinfo=None)
        if event: events.append(event)
    return events


def restrict_user(actor: Actor, db: Session, user_id: int, reason: str, minutes: int | None, *, notify=True) -> dict:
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
    db.flush()
    if user.role == "student":
        insert_notification(db, user_id, "system", f"system:restrict:{record.id}",
                            "社区发言权限已受限", body=record.reason, link_path="/community",
                            meta={"restriction_id": record.id})
    db.commit()
    from app.community.ws import close_user_connections

    if notify:
        close_user_connections(user_id, reason="restriction")
    return restriction_view(record, user)


def revoke_restriction(actor: Actor, db: Session, restriction_id: int) -> dict:
    record = db.get(ChatRestriction, restriction_id)
    if record is None:
        raise not_found("限制记录不存在")
    record.revoked_at = clock.now().replace(tzinfo=None)
    audit(db, actor.user_id, "chat.restriction_revoked", "restriction", record.id)
    recipient = db.get(User, record.user_id)
    if recipient is not None and recipient.role == "student":
        insert_notification(db, recipient.id, "system", f"system:restrict_revoke:{record.id}",
                            "社区发言限制已解除", link_path="/community", meta={"restriction_id": record.id})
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
