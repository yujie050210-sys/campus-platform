"""交流室 HTTP 接口（WebSocket 之外的补偿与历史读取）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_student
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


@router.get("/rooms")
def list_rooms(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    service.default_room(db)
    rooms = db.scalars(select(ChatRoom).order_by(ChatRoom.id)).all()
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
    after_seq: int = 0,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    return service.list_events(actor, db, room_id, after_seq)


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
