"""管理端：文档治理、构建任务、问答记录、反馈与聊天治理。"""
from __future__ import annotations

import json
from datetime import date

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_actor, require_admin
from app.community import service as chat
from app.conversations.service import message_view
from app.core.clock import iso
from app.core.db import get_db
from app.core.errors import not_found
from app.db.models import (
    Conversation,
    Document,
    DocumentChunk,
    DocumentVersion,
    Feedback,
    IngestionTask,
    Message,
    RetrievalRecord,
    User,
)
from app.knowledge import service as knowledge
from app.study.summary import study_summary

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[])


def _admin(actor: Actor = Depends(require_actor)) -> Actor:
    return require_admin(actor)


class VersionPatch(BaseModel):
    publisher: str | None = None
    source_url: str | None = None
    effective_at: str | None = None
    expires_at: str | None = None
    departments: list[str] | None = None
    grades: list[str] | None = None


class PublishInput(BaseModel):
    replaces_version_ids: list[int] = []
    expected_version: int | None = None


class WithdrawInput(BaseModel):
    reason: str


class FeedbackPatch(BaseModel):
    status: str
    resolution: str = ""


class ReportPatch(BaseModel):
    action: str = "resolve"
    resolution: str = ""


class RestrictInput(BaseModel):
    user_id: int
    reason: str = ""
    minutes: int | None = 60


@router.get("/overview")
def overview(actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    data = knowledge.admin_overview(db)
    pending_versions = db.execute(
        select(DocumentVersion, Document)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(DocumentVersion.status == "ready", Document.scope == "campus")
        .order_by(DocumentVersion.updated_at.desc())
        .limit(5)
    ).all()
    failed_tasks = db.execute(
        select(IngestionTask, DocumentVersion, Document)
        .join(DocumentVersion, DocumentVersion.id == IngestionTask.version_id)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(IngestionTask.status == "failed")
        .order_by(IngestionTask.updated_at.desc())
        .limit(5)
    ).all()
    data["pending_list"] = [
        {
            "version_id": v.id,
            "title": d.title,
            "version_no": v.version_no,
            "updated_at": iso(v.updated_at),
        }
        for v, d in pending_versions
    ]
    data["failed_list"] = [
        {
            "task_id": t.id,
            "version_id": v.id,
            "title": d.title,
            "error": t.error_message,
            "updated_at": iso(t.updated_at),
        }
        for t, v, d in failed_tasks
    ]
    return data


@router.get("/meta")
def meta(actor: Actor = Depends(_admin)):
    return {
        "departments": [
            "文化与传媒学院",
            "数学与大数据学院",
            "人工智能学院",
            "电子信息与电气工程学院",
            "材料科学与工程学院",
            "经济管理学院",
            "外国语学院",
            "教育学院",
            "体育学院",
            "音乐学院",
            "美术与设计学院",
        ],
        "grades": ["2022级", "2023级", "2024级", "2025级"],
        "categories": ["教务制度", "学籍管理", "奖助学金", "培养方案", "毕业设计", "课程资料", "综合"],
        "accept": [".pdf", ".docx", ".md", ".txt"],
    }


@router.get("/documents")
def list_documents(
    q: str | None = None,
    status: str | None = None,
    category: str | None = None,
    page: int = 1,
    page_size: int = 20,
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    stmt = select(Document).where(Document.scope == "campus", Document.status == "active")
    if q:
        stmt = stmt.where(Document.title.contains(q))
    if category:
        stmt = stmt.where(Document.category == category)
    if status:
        stmt = stmt.where(
            Document.id.in_(
                select(DocumentVersion.document_id).where(DocumentVersion.status == status)
            )
        )
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    page = max(1, page)
    page_size = min(max(1, page_size), 100)
    documents = db.scalars(
        stmt.order_by(Document.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    return {
        "items": [knowledge.document_view(db, d) for d in documents],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.post("/documents")
async def create_document(
    file: UploadFile = File(...),
    title: str = Form(...),
    category: str = Form(default="综合"),
    publisher: str = Form(default="重庆文理学院"),
    source_url: str = Form(default=""),
    published_at: str = Form(default=""),
    effective_at: str = Form(default=""),
    expires_at: str = Form(default=""),
    departments: str = Form(default="[]"),
    grades: str = Form(default="[]"),
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    return knowledge.ingest_document(
        actor,
        db,
        filename=file.filename or "upload.txt",
        content=await file.read(),
        title=title,
        category=category,
        scope="campus",
        document_id=None,
        publisher=publisher,
        source_url=source_url,
        published_at=published_at,
        effective_at=effective_at,
        expires_at=expires_at,
        departments=_loads(departments),
        grades=_loads(grades),
    )


@router.get("/documents/{document_id}")
def get_document(document_id: int, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    document = db.get(Document, document_id)
    if document is None or document.scope != "campus":
        raise not_found("文档不存在")
    return knowledge.document_view(db, document)


@router.post("/documents/{document_id}/versions")
async def upload_version(
    document_id: int,
    file: UploadFile = File(...),
    publisher: str = Form(default="重庆文理学院"),
    source_url: str = Form(default=""),
    published_at: str = Form(default=""),
    effective_at: str = Form(default=""),
    expires_at: str = Form(default=""),
    departments: str = Form(default="[]"),
    grades: str = Form(default="[]"),
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    document = db.get(Document, document_id)
    if document is None:
        raise not_found("文档不存在")
    return knowledge.ingest_document(
        actor,
        db,
        filename=file.filename or "upload.txt",
        content=await file.read(),
        title=document.title,
        category=document.category,
        scope="campus",
        document_id=document_id,
        publisher=publisher,
        source_url=source_url,
        published_at=published_at,
        effective_at=effective_at,
        expires_at=expires_at,
        departments=_loads(departments),
        grades=_loads(grades),
    )


@router.get("/versions/{version_id}")
def get_version(version_id: int, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    version = db.get(DocumentVersion, version_id)
    if version is None:
        raise not_found("版本不存在")
    document = db.get(Document, version.document_id)
    return knowledge.version_view(version, document)


@router.patch("/versions/{version_id}")
def patch_version(
    version_id: int, payload: VersionPatch, actor: Actor = Depends(_admin), db: Session = Depends(get_db)
):
    version = db.get(DocumentVersion, version_id)
    if version is None:
        raise not_found("版本不存在")
    if version.status == "published":
        from app.core.errors import conflict

        raise conflict("已发布版本正文不可原地修改，请上传新版本", "INVALID_STATE")
    if payload.publisher is not None:
        version.publisher = payload.publisher
    if payload.source_url is not None:
        version.source_url = payload.source_url
    if payload.effective_at is not None:
        version.effective_at = _date(payload.effective_at)
    if payload.expires_at is not None:
        version.expires_at = _date(payload.expires_at)
    if payload.departments is not None:
        version.departments_json = json.dumps(payload.departments, ensure_ascii=False)
    if payload.grades is not None:
        version.grades_json = json.dumps(payload.grades, ensure_ascii=False)
    db.commit()
    return knowledge.version_view(version, db.get(Document, version.document_id))


@router.get("/versions/{version_id}/preview")
def preview_version(version_id: int, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    version = db.get(DocumentVersion, version_id)
    if version is None:
        raise not_found("版本不存在")
    document = db.get(Document, version.document_id)
    chunks = db.scalars(
        select(DocumentChunk)
        .where(DocumentChunk.version_id == version.id)
        .order_by(DocumentChunk.chunk_index)
        .limit(50)
    ).all()
    return {
        "version": knowledge.version_view(version, document),
        "chunks": [
            {
                "id": c.id,
                "chunk_index": c.chunk_index,
                "content": c.content,
                "heading_path": c.heading_path,
                "locator": json.loads(c.locator_json or "{}"),
            }
            for c in chunks
        ],
    }


@router.post("/versions/{version_id}/publish")
def publish_version(
    version_id: int, payload: PublishInput, actor: Actor = Depends(_admin), db: Session = Depends(get_db)
):
    return knowledge.publish_version(actor, db, version_id, payload.replaces_version_ids, payload.expected_version)


@router.post("/versions/{version_id}/withdraw")
def withdraw_version(
    version_id: int, payload: WithdrawInput, actor: Actor = Depends(_admin), db: Session = Depends(get_db)
):
    return knowledge.withdraw_version(actor, db, version_id, payload.reason)


@router.post("/versions/{version_id}/retry")
def retry_version(version_id: int, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    return knowledge.retry_build(actor, db, version_id)


@router.get("/tasks")
def list_tasks(
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    stmt = select(IngestionTask)
    if status:
        stmt = stmt.where(IngestionTask.status == status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(
        stmt.order_by(IngestionTask.updated_at.desc())
        .offset((max(1, page) - 1) * min(page_size, 100))
        .limit(min(page_size, 100))
    ).all()
    items = []
    for task in rows:
        version = db.get(DocumentVersion, task.version_id)
        document = db.get(Document, version.document_id) if version else None
        items.append(
            {
                "id": task.id,
                "version_id": task.version_id,
                "document_title": document.title if document else "",
                "version_no": version.version_no if version else 0,
                "stage": task.stage,
                "status": task.status,
                "attempt": task.attempt,
                "progress": task.progress,
                "error_message": task.error_message,
                "updated_at": iso(task.updated_at),
            }
        )
    return {"items": items, "total": total}


@router.get("/tasks/{task_id}")
def get_task(task_id: int, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    task = db.get(IngestionTask, task_id)
    if task is None:
        raise not_found("任务不存在")
    version = db.get(DocumentVersion, task.version_id)
    document = db.get(Document, version.document_id) if version else None
    return {
        "id": task.id,
        "version_id": task.version_id,
        "document_title": document.title if document else "",
        "version_no": version.version_no if version else 0,
        "stage": task.stage,
        "status": task.status,
        "attempt": task.attempt,
        "progress": task.progress,
        "error_message": task.error_message,
        "updated_at": iso(task.updated_at),
        "can_retry": task.status == "failed" and task.attempt < 3,
    }


@router.get("/messages")
def list_conversations(
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    stmt = select(Conversation).where(Conversation.scope == "campus", Conversation.deleted_at.is_(None))
    if q:
        stmt = stmt.where(Conversation.title.contains(q))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(
        stmt.order_by(Conversation.last_message_at.desc())
        .offset((max(1, page) - 1) * min(page_size, 100))
        .limit(min(page_size, 100))
    ).all()
    items = []
    for conversation in rows:
        last = db.scalar(
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.id.desc())
        )
        user = db.get(User, conversation.user_id)
        items.append(
            {
                "id": conversation.id,
                "title": conversation.title,
                "owner": user.display_name if user else "",
                "owner_department": user.department if user else "",
                "last_status": last.answer_status if last and last.role == "assistant" else None,
                "last_message_at": iso(conversation.last_message_at),
                "message_count": db.scalar(
                    select(func.count(Message.id)).where(Message.conversation_id == conversation.id)
                )
                or 0,
            }
        )
    return {"items": items, "total": total}


@router.get("/messages/{conversation_id}")
def get_conversation(conversation_id: int, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None or conversation.scope != "campus":
        raise not_found("会话不存在或不在校园问答范围")
    messages = db.scalars(
        select(Message).where(Message.conversation_id == conversation.id).order_by(Message.id)
    ).all()
    detail = []
    for message in messages:
        view = message_view(db, message)
        records = db.scalars(
            select(RetrievalRecord)
            .where(RetrievalRecord.message_id == message.id)
            .order_by(RetrievalRecord.rank)
        ).all()
        view["retrieval"] = [
            {
                "chunk_id": r.chunk_id,
                "rank": r.rank,
                "raw_distance": r.raw_distance,
                "selected": r.selected,
            }
            for r in records
        ]
        detail.append(view)
    return {
        "conversation": {
            "id": conversation.id,
            "title": conversation.title,
            "created_at": iso(conversation.created_at),
        },
        "messages": detail,
    }


@router.get("/feedback")
def list_feedback(
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    stmt = select(Feedback)
    if status:
        stmt = stmt.where(Feedback.status == status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(
        stmt.order_by(Feedback.created_at.desc())
        .offset((max(1, page) - 1) * min(page_size, 100))
        .limit(min(page_size, 100))
    ).all()
    items = []
    for record in rows:
        message = db.get(Message, record.message_id)
        conversation = db.get(Conversation, message.conversation_id) if message else None
        user = db.get(User, record.user_id)
        items.append(
            {
                "id": record.id,
                "message_id": record.message_id,
                "question": conversation.title if conversation else "",
                "answer_preview": (message.content or "")[:160] if message else "",
                "rating": record.rating,
                "issue_type": record.issue_type,
                "comment": record.comment,
                "status": record.status,
                "resolution": record.resolution,
                "owner": user.display_name if user else "",
                "created_at": iso(record.created_at),
            }
        )
    return {"items": items, "total": total}


@router.patch("/feedback/{feedback_id}")
def patch_feedback(
    feedback_id: int, payload: FeedbackPatch, actor: Actor = Depends(_admin), db: Session = Depends(get_db)
):
    from app.core.errors import invalid

    record = db.get(Feedback, feedback_id)
    if record is None:
        raise not_found("反馈不存在")
    if payload.status not in {"pending", "processing", "resolved"}:
        raise invalid("未知的处理状态")
    if payload.status == "resolved" and not payload.resolution.strip():
        raise invalid("标记已解决必须填写处理说明")
    record.status = payload.status
    record.resolution = payload.resolution[:1000]
    record.handler_id = actor.user_id
    db.commit()
    return {"ok": True, "status": record.status}


@router.get("/chat-reports")
def list_reports(actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    return {"items": chat.list_reports(db)}


@router.patch("/chat-reports/{report_id}")
def patch_report(
    report_id: int, payload: ReportPatch, actor: Actor = Depends(_admin), db: Session = Depends(get_db)
):
    return chat.resolve_report(actor, db, report_id, payload.action, payload.resolution)


@router.get("/chat-restrictions")
def list_restrictions(actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    from app.db.models import ChatRestriction

    rows = db.scalars(select(ChatRestriction).order_by(ChatRestriction.created_at.desc()).limit(50)).all()
    return {"items": [chat.restriction_view(r, db.get(User, r.user_id)) for r in rows]}


@router.post("/chat-restrictions")
def create_restriction(payload: RestrictInput, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    return chat.restrict_user(actor, db, payload.user_id, payload.reason, payload.minutes)


@router.post("/chat-restrictions/{restriction_id}/revoke")
def revoke_restriction(restriction_id: int, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    return chat.revoke_restriction(actor, db, restriction_id)


@router.get("/users")
def list_users(actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(User).where(User.role == "student").order_by(User.id)).all()
    return {
        "items": [
            {"id": u.id, "name": u.display_name, "username": u.username, "department": u.department, "grade": u.grade}
            for u in rows
        ]
    }


@router.get("/learners/{user_id}/summary")
def learner_summary(
    user_id: int,
    start: str | None = None,
    end: str | None = None,
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    """仅返回聚合数字，不提供私人笔记与完整会话正文。"""
    user = db.get(User, user_id)
    if user is None:
        raise not_found("用户不存在")
    actor_like = type("A", (), {"user_id": user.id, "role": user.role})()  # type: ignore[arg-type]
    today = date.today()
    data = study_summary(
        actor_like, db, date.fromisoformat(start) if start else today.replace(day=1), date.fromisoformat(end) if end else today
    )
    return {"user": {"id": user.id, "name": user.display_name}, "aggregate": data["totals"], "streak": data["streak"]}


def _loads(raw: str) -> list[str]:
    try:
        value = json.loads(raw or "[]")
        return [str(v) for v in value] if isinstance(value, list) else []
    except json.JSONDecodeError:
        return [part.strip() for part in (raw or "").split(",") if part.strip()]


def _date(raw: str | None):
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None
