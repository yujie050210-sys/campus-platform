"""交流室 HTTP 接口（WebSocket 之外的补偿与历史读取）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.auth.service import Actor, effective_school_id, require_student
from app.community import service
from app.community.ws import hub
from app.core.db import get_db
from app.db.models import ChatRoom

router = APIRouter(tags=["community"])


class MessageInput(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    client_message_id: str = Field(min_length=4, max_length=64)
    reply_to: int | None = None


class ReportInput(BaseModel):
    reason: str = ""


class FeedInput(BaseModel):
    checkin_id: int = Field(gt=0)
    scope: str = Field(pattern="^(campus|national)$")
    share_text: str | None = Field(default=None, max_length=300)
    anonymous: bool = False


@router.get("/rooms")
def list_rooms(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    service.ensure_community_rooms(db, actor.school_id)
    rooms = db.scalars(select(ChatRoom).where(service.accessible_rooms(actor)).order_by(ChatRoom.id)).all()
    from app.community.service import active_restriction

    restriction = active_restriction(db, actor.user_id)
    return {
        "items": [
            {
                "id": room.id,
                "name": room.name,
                "description": room.description,
                "is_open": room.is_open,
                "online": hub.online(room.id),
                "last_seq": room.last_seq,
                "room_kind": room.room_kind,
                "school_id": room.school_id,
            }
            for room in rooms
        ],
        "restriction": (
            {"reason": restriction.reason, "until": restriction.until.isoformat() if restriction.until else None}
            if restriction
            else None
        ),
    }


@router.get("/rooms/{room_id}/messages")
def get_messages(
    room_id: int,
    before_seq: int | None = Query(default=None),
    limit: int = 30,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    return service.list_messages(actor, db, room_id, before_seq, limit)


@router.get("/rooms/{room_id}/events")
def get_events(
    room_id: int,
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    return service.list_events(actor, db, room_id, after_seq, limit)


@router.post("/rooms/{room_id}/messages")
def post_message(
    room_id: int, payload: MessageInput, actor: Actor = Depends(require_student), db: Session = Depends(get_db)
):
    view, replayed = service.persist_message(
        actor, db, room_id, payload.text, payload.reply_to, payload.client_message_id
    )
    return {"message": view, "replayed": replayed}


@router.post("/chat/messages/{message_id}/report")
def report_message(
    message_id: int, payload: ReportInput, actor: Actor = Depends(require_student), db: Session = Depends(get_db)
):
    return service.report_message(actor, db, message_id, payload.reason)


@router.post("/community/feed/checkins")
def share_checkin(payload: FeedInput, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.share_checkin(actor, db, payload.checkin_id, payload.scope, payload.share_text, payload.anonymous)


@router.delete("/community/feed/checkins")
def retract_checkin(payload: FeedInput, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.retract_checkin(actor, db, payload.checkin_id, payload.scope)


@router.get("/community/presence")
def presence(room_id: int | None = None, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    from app.community.ws import presence_view
    room = service._accessible_room(actor, db, room_id) if room_id is not None else service.default_room(db, actor.school_id)
    return presence_view(room.id, room.school_id, room.room_kind)
