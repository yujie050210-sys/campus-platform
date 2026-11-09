"""会话、问答、来源与反馈接口。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_student
from app.conversations import service
from app.core.db import get_db
from app.knowledge import service as knowledge

router = APIRouter(tags=["assistant"])


class ConversationInput(BaseModel):
    scope: str = "campus"
    title: str | None = None


class ConversationPatch(BaseModel):
    title: str = Field(min_length=1, max_length=160)


class MessageInput(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    client_request_id: str = Field(min_length=4, max_length=64)


class FeedbackInput(BaseModel):
    rating: str
    issue_type: str = ""
    comment: str = ""


@router.get("/conversations")
def list_conversations(
    scope: str | None = Query(default=None),
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    return {"items": service.list_conversations(actor, db, scope)}


@router.post("/conversations")
def create_conversation(payload: ConversationInput, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.create_conversation(actor, db, payload.scope, payload.title)


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: int, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.get_conversation(actor, db, conversation_id)


@router.patch("/conversations/{conversation_id}")
def patch_conversation(
    conversation_id: int, payload: ConversationPatch, actor: Actor = Depends(require_student), db: Session = Depends(get_db)
):
    return service.rename_conversation(actor, db, conversation_id, payload.title)


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: int, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.delete_conversation(actor, db, conversation_id)


@router.get("/conversations/{conversation_id}/messages")
def list_messages(conversation_id: int, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    payload = service.get_conversation(actor, db, conversation_id)
    return {"items": payload["messages"], "snapshot": payload["snapshot"]}


@router.post("/conversations/{conversation_id}/messages")
def post_message(
    conversation_id: int, payload: MessageInput, actor: Actor = Depends(require_student), db: Session = Depends(get_db)
):
    return service.send_message(actor, db, conversation_id, payload.content, payload.client_request_id)


@router.get("/sources/{citation_id}")
def get_source(citation_id: int, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return knowledge.get_source(actor, db, citation_id)


@router.post("/messages/{message_id}/feedback")
def post_feedback(
    message_id: int, payload: FeedbackInput, actor: Actor = Depends(require_student), db: Session = Depends(get_db)
):
    return service.submit_feedback(actor, db, message_id, payload.rating, payload.issue_type, payload.comment)
