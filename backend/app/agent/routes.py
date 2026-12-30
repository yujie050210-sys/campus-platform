"""Agent 接口。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent import runtime
from app.auth.service import Actor, require_student
from app.core.db import get_db
from app.projects.routes import optional_project

router = APIRouter(prefix="/agent", tags=["agent"])


class AgentRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: int | None = None


class ConfirmInput(BaseModel):
    preview_hash: str = Field(min_length=8, max_length=128)


@router.post("/runs")
def post_run(
    payload: AgentRequest,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    project_id: int | None = Depends(optional_project),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    try:
        result = runtime.run_agent(actor, db, payload.message, payload.conversation_id, idempotency_key, project_id=project_id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.post("/actions/{action_id}/confirm")
def post_confirm(
    action_id: int,
    payload: ConfirmInput,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    project_id: int | None = Depends(optional_project),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    try:
        result = runtime.confirm_action(actor, db, action_id, payload.preview_hash, idempotency_key, project_id=project_id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.post("/actions/{action_id}/cancel")
def post_cancel(action_id: int, actor: Actor = Depends(require_student), db: Session = Depends(get_db),
                project_id: int | None = Depends(optional_project)):
    try:
        result = runtime.cancel_action(actor, db, action_id, project_id=project_id)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.get("/actions")
def get_actions(actor: Actor = Depends(require_student), db: Session = Depends(get_db),
                project_id: int | None = Depends(optional_project)):
    return {"items": runtime.list_actions(actor, db, project_id=project_id)}
