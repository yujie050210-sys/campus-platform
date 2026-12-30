"""会话、问答、来源与反馈接口。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_student
from app.conversations import service
from app.core.db import get_db
from app.projects.routes import optional_project
from app.core.resource_limits import generation_limiter
from app.knowledge import service as knowledge

router = APIRouter(tags=["assistant"])


class ConversationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: str = "campus"
    title: str | None = None
    project_id: int | None = Field(default=None, strict=True, gt=0)
    context_mode: Literal["legacy", "per_turn"] = "legacy"


class ConversationPatch(BaseModel):
    title: str = Field(min_length=1, max_length=160)


class MessageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=2000)
    client_request_id: str = Field(min_length=4, max_length=64)


class FeedbackInput(BaseModel):
    rating: str
    issue_type: str = ""
    comment: str = ""


@router.get("/conversations")
def list_conversations(
    scope: str | None = Query(default=None),
    project_id: int | None = Depends(optional_project),
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    return {"items": service.list_conversations(actor, db, scope, project_id=project_id)}


@router.post("/conversations")
def create_conversation(
    payload: ConversationInput, actor: Actor = Depends(require_student), db: Session = Depends(get_db),
    key: str | None = Header(default=None, alias="X-Idempotency-Key", min_length=1, max_length=80),
):
    if payload.context_mode == "legacy" and "project_id" in payload.model_fields_set:
        from app.core.errors import invalid
        raise invalid("旧会话不能指定项目")
    return service.create_conversation(
        actor, db, payload.scope, payload.title, project_id=payload.project_id,
        context_mode=payload.context_mode, key=key,
    )


@router.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: int, project_id: int | None = Depends(optional_project),
    actor: Actor = Depends(require_student), db: Session = Depends(get_db),
):
    return service.get_conversation(actor, db, conversation_id, project_id=project_id)


@router.patch("/conversations/{conversation_id}")
def patch_conversation(
    conversation_id: int, payload: ConversationPatch, project_id: int | None = Depends(optional_project),
    actor: Actor = Depends(require_student), db: Session = Depends(get_db),
):
    return service.rename_conversation(actor, db, conversation_id, payload.title, project_id=project_id)


@router.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: int, project_id: int | None = Depends(optional_project),
    actor: Actor = Depends(require_student), db: Session = Depends(get_db),
):
    return service.delete_conversation(actor, db, conversation_id, project_id=project_id)


@router.get("/conversations/{conversation_id}/messages")
def list_messages(
    conversation_id: int, project_id: int | None = Depends(optional_project),
    actor: Actor = Depends(require_student), db: Session = Depends(get_db),
):
    payload = service.get_conversation(actor, db, conversation_id, project_id=project_id)
    return {"items": payload["messages"], "snapshot": payload["snapshot"]}


@router.post("/conversations/{conversation_id}/messages")
def post_message(
    conversation_id: int, payload: MessageInput, project_id: int | None = Depends(optional_project),
    actor: Actor = Depends(require_student), db: Session = Depends(get_db),
):
    service.require_legacy_conversation(actor, db, conversation_id, project_id)
    generation_limiter.check(actor, db)
    return service.send_message(actor, db, conversation_id, payload.content, payload.client_request_id)


@router.post("/conversations/{conversation_id}/messages/stream")
def post_message_stream(
    conversation_id: int, payload: MessageInput, project_id: int | None = Depends(optional_project),
    actor: Actor = Depends(require_student), db: Session = Depends(get_db),
):
    service.require_legacy_conversation(actor, db, conversation_id, project_id)
    generation_limiter.check(actor, db)
    events = service.stream_message(actor, db, conversation_id, payload.content, payload.client_request_id)
    return StreamingResponse(events, media_type="text/event-stream; charset=utf-8",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


@router.post("/conversations/{conversation_id}/prepare-retrieval")
def prepare_retrieval(
    conversation_id: int, payload: MessageInput, project_id: int | None = Depends(optional_project),
    actor: Actor = Depends(require_student), db: Session = Depends(get_db),
):
    service.require_legacy_conversation(actor, db, conversation_id, project_id)
    generation_limiter.check(actor, db)
    return service.prepare_retrieval(actor, db, conversation_id, payload.content, payload.client_request_id)


class CommitLocalAnswerInput(BaseModel):
    retrieval_ticket: str = Field(min_length=1, max_length=1023)
    answer_text: str = Field(min_length=1, max_length=4000)


@router.post("/conversations/{conversation_id}/commit-local-answer")
def commit_local_answer(
    conversation_id: int, payload: CommitLocalAnswerInput, project_id: int | None = Depends(optional_project),
    actor: Actor = Depends(require_student), db: Session = Depends(get_db),
):
    service.require_legacy_conversation(actor, db, conversation_id, project_id)
    return service.commit_local_answer(actor, db, conversation_id, payload.retrieval_ticket, payload.answer_text)


@router.get("/sources/{citation_id}")
def get_source(citation_id: int, actor: Actor = Depends(require_student), db: Session = Depends(get_db),
               project_id: int | None = Depends(optional_project)):
    return knowledge.get_source(actor, db, citation_id, project_id=project_id)


@router.post("/messages/{message_id}/feedback")
def post_feedback(
    message_id: int, payload: FeedbackInput, project_id: int | None = Depends(optional_project),
    actor: Actor = Depends(require_student), db: Session = Depends(get_db)
):
    return service.submit_feedback(actor, db, message_id, payload.rating, payload.issue_type, payload.comment, project_id=project_id)


class CancelMessageInput(BaseModel):
    request_id: str


@router.post("/conversations/{conversation_id}/messages/cancel")
def cancel_message(
    conversation_id: int, payload: CancelMessageInput, project_id: int | None = Depends(optional_project),
    actor: Actor = Depends(require_student), db: Session = Depends(get_db),
):
    service.require_legacy_conversation(actor, db, conversation_id, project_id)
    return service.cancel_message(actor, db, conversation_id, payload.request_id)
