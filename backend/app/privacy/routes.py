"""本人数据导出与清理。"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.service import Actor, audit, hash_password, require_student, verify_password
from app.core.clock import clock, iso
from app.core.db import get_db
from app.core.errors import AppError, invalid
from app.db.models import (
    Conversation,
    DailyCheckin,
    Document,
    DocumentChunk,
    DocumentVersion,
    FocusSession,
    Message,
    StudyPlan,
    StudyTask,
    User,
)

router = APIRouter(prefix="/privacy", tags=["privacy"])


class DeleteInput(BaseModel):
    password: str
    scopes: list[str] = ["personal_documents", "conversations", "study"]
    confirm: bool = False


@router.get("/export")
def export_data(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    user = db.get(User, actor.user_id)
    if user is None:
        raise AppError("NOT_FOUND", "账号不存在", 404)

    plans = db.scalars(select(StudyPlan).where(StudyPlan.owner_id == user.id)).all()
    tasks = db.scalars(select(StudyTask).where(StudyTask.owner_id == user.id)).all()
    sessions = db.scalars(select(FocusSession).where(FocusSession.owner_id == user.id)).all()
    checkins = db.scalars(select(DailyCheckin).where(DailyCheckin.user_id == user.id)).all()
    conversations = db.scalars(select(Conversation).where(Conversation.user_id == user.id)).all()
    documents = db.scalars(
        select(Document).where(Document.scope == "personal", Document.owner_id == user.id)
    ).all()

    messages = []
    for conversation in conversations:
        for message in db.scalars(select(Message).where(Message.conversation_id == conversation.id)):
            messages.append(
                {
                    "conversation_id": conversation.id,
                    "role": message.role,
                    "content": message.content,
                    "created_at": iso(message.created_at),
                }
            )

    payload = {
        "exported_at": iso(clock.now()),
        "profile": {
            "username": user.username,
            "display_name": user.display_name,
            "department": user.department,
            "grade": user.grade,
            "role": user.role,
        },
        "plans": [{"id": p.id, "title": p.title, "goal": p.goal, "start": p.start_date.isoformat(), "end": p.end_date.isoformat()} for p in plans],
        "tasks": [
            {"id": t.id, "title": t.title, "date": t.scheduled_date.isoformat(), "status": t.status}
            for t in tasks
        ],
        "focus_sessions": [
            {
                "id": s.id,
                "status": s.status,
                "target_minutes": s.target_minutes,
                "accumulated_seconds": s.accumulated_seconds,
                "started_at": iso(s.started_at),
            }
            for s in sessions
        ],
        "checkins": [{"date": c.local_date.isoformat(), "note": c.note} for c in checkins],
        "personal_documents": [{"id": d.id, "title": d.title, "scope": d.scope} for d in documents],
        "conversations": [
            {"id": c.id, "scope": c.scope, "title": c.title, "created_at": iso(c.created_at)} for c in conversations
        ],
        "messages": messages,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    # 导出内容不得包含凭据字段
    for forbidden in ("password_hash", "token_hash", "csrf_token"):
        assert forbidden not in text
    from fastapi.responses import Response

    return Response(
        content=text,
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="my-data.json"'},
    )


@router.post("/delete-request")
def delete_request(payload: DeleteInput, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    user = db.get(User, actor.user_id)
    if user is None:
        raise AppError("NOT_FOUND", "账号不存在", 404)
    if not payload.confirm:
        raise invalid("需要显式确认清理范围")
    if not verify_password(payload.password, user.password_hash):
        raise AppError("PASSWORD_INVALID", "密码不正确，未执行任何清理", 422)
    allowed = {"personal_documents", "conversations", "study"}
    scopes = set(payload.scopes) & allowed
    if not scopes:
        raise invalid("请选择至少一个清理范围")

    removed = {}
    if "personal_documents" in scopes:
        documents = db.scalars(
            select(Document).where(Document.scope == "personal", Document.owner_id == user.id)
        ).all()
        count = 0
        for document in documents:
            versions = db.scalars(select(DocumentVersion).where(DocumentVersion.document_id == document.id)).all()
            for version in versions:
                db.query(DocumentChunk).filter(DocumentChunk.version_id == version.id).delete()
                path = Path(version.file_path)
                if path.exists():
                    try:
                        path.unlink()
                    except OSError:
                        pass
                version.status = "deleted"
            document.status = "deleted"
            count += 1
        removed["personal_documents"] = count

    if "conversations" in scopes:
        conversations = db.scalars(select(Conversation).where(Conversation.user_id == user.id)).all()
        for conversation in conversations:
            conversation.deleted_at = clock.now().replace(tzinfo=None)
        removed["conversations"] = len(conversations)

    if "study" in scopes:
        tasks = db.scalars(select(StudyTask).where(StudyTask.owner_id == user.id)).all()
        plans = db.scalars(select(StudyPlan).where(StudyPlan.owner_id == user.id)).all()
        sessions = db.scalars(select(FocusSession).where(FocusSession.owner_id == user.id)).all()
        checkins = db.scalars(select(DailyCheckin).where(DailyCheckin.user_id == user.id)).all()
        for item in tasks + plans + sessions + checkins:
            db.delete(item)
        removed["study"] = len(tasks) + len(plans) + len(sessions) + len(checkins)

    audit(db, user.id, "privacy.delete", "user", user.id, json.dumps({"scopes": sorted(scopes), "removed": removed}))
    db.commit()
    return {
        "ok": True,
        "removed": removed,
        "scopes": sorted(scopes),
        "note": "聊天室内已发送给其他人的消息按治理规则保留，不在本次清理范围内。",
    }
