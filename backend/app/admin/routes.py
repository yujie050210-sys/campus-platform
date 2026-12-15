"""管理端：文档治理、构建任务、问答记录、反馈与聊天治理。"""
from __future__ import annotations

import json
from datetime import date

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, Header, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, or_, select, text as sql_text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.academics import schemas as academic_schemas, service as academic_service
from app.academics import rules as academic_rules
from app.auth.service import Actor, effective_school_id, require_actor, require_admin
from app.community import service as chat
from app.conversations.service import message_view
from app.core import db_locks
from app.core.clock import clock, iso
from app.core.db import get_db
from app.core.errors import AppError, conflict, invalid, not_found
from app.core.upload_guard import read_json_body
from app.core.resource_limits import ingestion_slot, read_upload, upload_limiter
from app.db.models import (
    AcademicGraduationRule,
    Conversation,
    Document,
    DocumentChunk,
    DocumentVersion,
    Feedback,
    IngestionTask,
    Message,
    RetrievalRecord,
    TrackSchoolRule,
    User,
)
from app.knowledge import service as knowledge
from app.knowledge.sources import build_source_ref, require_knowledge_boundary
from app.study.summary import study_summary
from app.tracks.service import school_item, replace_school_rules

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[])


def _admin(actor: Actor = Depends(require_actor)) -> Actor:
    return require_admin(actor)


@router.put("/academics/calendar/{term}")
async def replace_academic_calendar(
    term: str,
    request: Request,
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    term = academic_schemas.normalize_configuration_key(term, "term", 32)
    payload = academic_schemas.normalize_calendar_body(await read_json_body(request))
    try:
        result = academic_service.replace_term_calendar(db, term, payload)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return result


@router.put("/academics/bell-schedules/{campus}")
async def replace_academic_bell_schedule(
    campus: str,
    request: Request,
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    campus = academic_schemas.normalize_configuration_key(campus, "campus", 64)
    payload = academic_schemas.normalize_bell_schedule_body(await read_json_body(request))
    try:
        result = academic_service.replace_bell_schedule(db, campus, payload)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return result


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
        .where(IngestionTask.status.in_(("failed", "dead_letter")), Document.scope == "campus")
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


@router.get("/knowledge-gaps")
def knowledge_gaps(
    limit: int = 50,
    days: int | None = Query(default=None, ge=1, le=90),
    school_id: int | None = Query(default=None, ge=1),
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    """知识缺口：聚合校园问答中的拒答与澄清，作为补文档的依据。"""
    return knowledge.knowledge_gaps(db, limit=min(max(limit, 1), 100), days=days, school_id=school_id)


@router.get("/rag-metrics")
def rag_metrics(
    days: int = Query(default=14, ge=1, le=90),
    school_id: int | None = Query(default=None, ge=1),
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    from app.admin.rag_metrics import rag_metrics as aggregate
    return aggregate(db, days=days, school_id=school_id)


@router.post("/eval-candidates/export")
def export_eval_candidates(
    payload: dict | None = None,
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    from app.admin.eval_candidates import export_candidates
    return export_candidates(db, actor, payload)


@router.get("/eval-candidates/exports/{batch_id}/download")
def download_eval_candidates(batch_id: str, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    from app.admin.eval_candidates import download_export
    content, filename = download_export(db, batch_id)
    return Response(content=content, media_type="application/x-ndjson",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "Cache-Control": "no-store"})


@router.post("/eval-candidates")
def create_eval_candidate(payload: dict, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    from app.admin.eval_candidates import create_candidate
    return create_candidate(db, actor, payload)


@router.get("/eval-candidates")
def list_eval_candidates(
    status: str | None = None,
    school_id: int | None = Query(default=None, ge=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    from app.admin.eval_candidates import list_candidates
    return list_candidates(db, status=status, school_id=school_id, page=page, page_size=page_size)


@router.patch("/eval-candidates/{candidate_id}")
def patch_eval_candidate(candidate_id: int, payload: dict, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    from app.admin.eval_candidates import patch_candidate
    return patch_candidate(db, actor, candidate_id, payload)


@router.delete("/eval-candidates/{candidate_id}")
def delete_eval_candidate(candidate_id: int, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    from app.admin.eval_candidates import delete_candidate
    return delete_candidate(db, actor, candidate_id)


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
    stmt = select(Document).where(Document.scope == "campus", Document.status == "active",
                                  Document.school_id == effective_school_id(actor))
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
def create_document(
    response: Response,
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
    upload_limiter.check(actor, db)
    with ingestion_slot():
        content = read_upload(file)
        use_async = bool(knowledge.settings.redis_url.strip())
        response.status_code = 202 if use_async else 200
        return knowledge.ingest_document(
            actor,
            db,
            filename=file.filename or "upload.txt",
            content=content,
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
            dispatch_async=use_async,
        )


@router.get("/documents/{document_id}")
def get_document(document_id: int, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    document = db.get(Document, document_id)
    if document is None or document.scope != "campus" or document.status != "active":
        raise not_found(knowledge._MISSING)
    require_knowledge_boundary(actor, document)
    return knowledge.document_view(db, document)


@router.post("/documents/{document_id}/versions")
def upload_version(
    document_id: int,
    response: Response,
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
    if document is None or document.scope != "campus" or document.status != "active":
        raise not_found(knowledge._MISSING)
    require_knowledge_boundary(actor, document)
    upload_limiter.check(actor, db)
    with ingestion_slot():
        content = read_upload(file)
        use_async = bool(knowledge.settings.redis_url.strip())
        response.status_code = 202 if use_async else 200
        return knowledge.ingest_document(
            actor,
            db,
            filename=file.filename or "upload.txt",
            content=content,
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
            dispatch_async=use_async,
        )


@router.get("/versions/{version_id}")
def get_version(version_id: int, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    version = knowledge.require_campus_version(actor, db, version_id)
    document = db.get(Document, version.document_id)
    return knowledge.version_view(version, document)


@router.patch("/versions/{version_id}")
def patch_version(
    version_id: int, payload: VersionPatch, actor: Actor = Depends(_admin), db: Session = Depends(get_db)
):
    version = knowledge.require_campus_version(actor, db, version_id)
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
    version = knowledge.require_campus_version(actor, db, version_id)
    document = db.get(Document, version.document_id)
    if version.status == "withdrawn":
        return {"version": knowledge.version_view(version, document), "chunks": []}
    if version.status not in ("ready", "published"):
        raise not_found(knowledge._MISSING)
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
                "section_id": c.section_id,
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
def retry_version(version_id: int, response: Response, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    response.status_code = 202 if knowledge.settings.redis_url.strip() else 200
    return knowledge.retry_build(actor, db, version_id)


@router.post("/tasks/{task_id}/retry")
def retry_task(task_id: int, response: Response, actor: Actor = Depends(_admin), db: Session = Depends(get_db),
               key: str | None = Header(default=None, alias="X-Idempotency-Key")):
    task = db.get(IngestionTask, task_id)
    if task is None:
        raise not_found(knowledge._MISSING)
    knowledge.require_campus_version(actor, db, task.version_id)
    response.status_code = 202 if knowledge.settings.redis_url.strip() else 200
    return knowledge.retry_task(actor, db, task, key)


@router.get("/tasks")
def list_tasks(
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    stmt = (
        select(IngestionTask)
        .join(DocumentVersion, DocumentVersion.id == IngestionTask.version_id)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(Document.scope == "campus", Document.school_id == effective_school_id(actor))
    )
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
                "can_retry": knowledge.task_view(task, version)["can_retry"],
                "is_dead_letter": task.status == "dead_letter",
            }
        )
    return {"items": items, "total": total}


@router.get("/tasks/{task_id}")
def get_task(task_id: int, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    # 任务存在性本身也经校园归属判定：个人/不存在任务同一 404，不区分存在性。
    task = db.get(IngestionTask, task_id)
    version = knowledge.require_campus_version(actor, db, task.version_id) if task is not None else None
    if task is None or version is None:
        raise not_found(knowledge._MISSING)
    document = db.get(Document, version.document_id)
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
        "can_retry": knowledge.task_view(task, version)["can_retry"],
        "is_dead_letter": task.status == "dead_letter",
    }


@router.get("/messages")
def list_conversations(
    q: str | None = None,
    page: int = 1,
    page_size: int = 20,
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    stmt = select(Conversation).join(User, User.id == Conversation.user_id).where(
        Conversation.scope == "campus", Conversation.deleted_at.is_(None),
        func.coalesce(User.school_id, 3442) == effective_school_id(actor),
    )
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
            .where(Message.conversation_id == conversation.id, Message.reason_code != "rag_pending",
                   Message.role.in_(("user", "assistant")))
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
                    select(func.count(Message.id)).where(Message.conversation_id == conversation.id,
                                                         Message.reason_code != "rag_pending",
                                                         Message.role.in_(("user", "assistant")))
                )
                or 0,
            }
        )
    return {"items": items, "total": total}


@router.get("/messages/{conversation_id}")
def get_conversation(conversation_id: int, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    conversation = db.scalar(select(Conversation).join(User, User.id == Conversation.user_id).where(
        Conversation.id == conversation_id, Conversation.scope == "campus", Conversation.deleted_at.is_(None),
        func.coalesce(User.school_id, 3442) == effective_school_id(actor),
    ))
    if conversation is None:
        raise not_found("会话不存在或不在校园问答范围")
    messages = db.scalars(
        select(Message).where(Message.conversation_id == conversation.id,
                              Message.reason_code != "rag_pending",
                              Message.role.in_(("user", "assistant"))).order_by(Message.id)
    ).all()
    detail = []
    usable = knowledge.resolve_access(actor, db, "campus")["usable_version_ids"]
    for message in messages:
        view = message_view(db, message, actor=actor)
        records = db.scalars(
            select(RetrievalRecord)
            .join(DocumentChunk, DocumentChunk.id == RetrievalRecord.chunk_id)
            .where(RetrievalRecord.message_id == message.id, DocumentChunk.version_id.in_(usable))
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
    stmt = (
        select(Feedback)
        .join(Message, Message.id == Feedback.message_id)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .join(User, User.id == Conversation.user_id)
        .where(Conversation.scope == "campus", Conversation.deleted_at.is_(None),
               func.coalesce(User.school_id, 3442) == effective_school_id(actor),
               Message.reason_code != "rag_pending", Message.role == "assistant")
    )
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
                "answer_preview": message_view(db, message, actor=actor)["content"][:160] if message else "",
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
    message = db.get(Message, record.message_id) if record is not None else None
    conversation = db.get(Conversation, message.conversation_id) if message is not None else None
    owner = db.get(User, conversation.user_id) if conversation is not None else None
    if (record is None or conversation is None or conversation.scope != "campus"
            or owner is None or (owner.school_id or 3442) != effective_school_id(actor)
            or conversation.deleted_at is not None or message.reason_code == "rag_pending"
            or message.role != "assistant"):
        raise not_found("反馈不存在")
    if payload.status not in {"pending", "processing", "resolved"}:
        raise invalid("未知的处理状态")
    if payload.status == "resolved" and not payload.resolution.strip():
        raise invalid("标记已解决必须填写处理说明")
    record.status = payload.status
    record.resolution = payload.resolution[:1000]
    record.handler_id = actor.user_id
    if payload.status == "resolved":
        from app.notifications.service import insert_notification
        recipient = db.get(User, record.user_id)
        if recipient is not None and recipient.role == "student":
            insert_notification(db, record.user_id, "system", f"system:feedback:{record.id}:resolved",
                                "反馈已处理", body=record.resolution, link_path="/assistant",
                                meta={"feedback_id": record.id})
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
    result = chat.restrict_user(actor, db, payload.user_id, payload.reason, payload.minutes, notify=False)
    from app.community.ws import close_user_connections
    close_user_connections(payload.user_id, reason="restriction")
    return result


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


class UserStatusPatch(BaseModel):
    status: str


@router.patch("/users/{user_id}")
def patch_user_status(user_id: int, payload: UserStatusPatch, actor: Actor = Depends(_admin), db: Session = Depends(get_db)):
    from app.auth.service import audit, revoke_sessions
    from app.community.ws import close_user_connections
    user=db.get(User,user_id)
    if user is None or user.role != "student":
        raise not_found("学生账号不存在")
    if payload.status not in {"active","disabled"}:
        raise invalid("未知账号状态")
    user.status=payload.status
    if payload.status=="disabled":
        revoke_sessions(db,user.id)
        from app.study.focus import revoke_user_focus
        revoke_user_focus(db,user.id,user.school_id or 3442)
    audit(db,actor.user_id,"admin.user_status","user",user.id,payload.status)
    db.commit()
    if payload.status=="disabled": close_user_connections(user.id)
    return {"ok":True,"status":user.status}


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


@router.put("/academics/rules")
async def replace_academic_rule(
    request: Request,
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    payload = await read_json_body(request)
    expected = {"department", "grade", "kind", "source_version_id", "rule_json"}
    if not isinstance(payload, dict) or set(payload) != expected:
        raise invalid("请求必须且仅包含规定的 5 个字段")
    for field, maximum in (("department", 64), ("grade", 16)):
        value = payload[field]
        if not isinstance(value, str) or not value.strip() or len(value) > maximum:
            raise invalid(f"{field} 长度或类型不正确")
    if payload["kind"] not in ("graduation", "degree"):
        raise invalid("kind 必须是 graduation 或 degree")
    source_id = payload["source_version_id"]
    if isinstance(source_id, bool) or not isinstance(source_id, int) or source_id <= 0:
        raise invalid("source_version_id 必须是正整数")
    rule_json = academic_rules.validate_rule_json(payload["rule_json"])
    source_ref = None
    if source_id <= 9223372036854775807:
        try:
            source_ref = build_source_ref(actor, db, "knowledge_version", source_id)
        except AppError as exc:
            if exc.code != "NOT_FOUND":
                raise
    if source_ref is None or source_ref["scope"] != "campus" or not source_ref["usable"]:
        raise invalid("规则必须绑定可用的校园来源", "RULE_SOURCE_UNUSABLE")
    group = (
        AcademicGraduationRule.department == payload["department"],
        AcademicGraduationRule.grade == payload["grade"],
        AcademicGraduationRule.kind == payload["kind"],
    )
    try:
        maximum = db.scalar(select(func.max(AcademicGraduationRule.version_no)).where(*group)) or 0
        previous = db.scalars(select(AcademicGraduationRule).where(
            *group, AcademicGraduationRule.status == "published",
        )).all()
        now = clock.now().replace(tzinfo=None)
        for rule in previous:
            rule.status = "superseded"
            rule.updated_at = now
        db.flush()
        current = AcademicGraduationRule(
            department=payload["department"], grade=payload["grade"], kind=payload["kind"],
            version_no=maximum + 1, status="published", source_version_id=source_id,
            rule_json=json.dumps(rule_json, ensure_ascii=False), created_at=now, updated_at=now,
        )
        db.add(current)
        db.flush()
        result = {
            "id": current.id,
            "department": current.department,
            "grade": current.grade,
            "kind": current.kind,
            "version_no": current.version_no,
            "status": current.status,
            "source_ref": source_ref,
            "updated_at": iso(current.updated_at),
        }
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return result


@router.put("/tracks/schools")
async def replace_track_schools(
    request: Request,
    actor: Actor = Depends(_admin),
    db: Session = Depends(get_db),
):
    if db.get_bind().dialect.name not in ("sqlite", "postgresql"):
        raise RuntimeError("B13-1b 的选校写事务原语仅实现 SQLite")
    payload = await read_json_body(request)
    if not isinstance(payload, dict) or set(payload) != {"items"}:
        raise invalid("请求必须且仅包含 items")
    if not isinstance(payload["items"], list) or len(payload["items"]) > 10:
        raise invalid("items 必须是最多 10 条的数组")
    expected = {"school_name", "major_name", "exam_subject", "retest_line", "admission_ratio", "source_version_id"}
    drafts = []
    for item in payload["items"]:
        if not isinstance(item, dict) or set(item) != expected:
            raise invalid("选校规则必须且仅包含规定的 6 个字段")
        draft = dict(item)
        for field in ("school_name", "major_name", "exam_subject"):
            value = draft[field]
            if not isinstance(value, str):
                raise invalid(f"{field} 必须是字符串")
            value = value.strip()
            if len(value) > 120 or (field != "exam_subject" and not value):
                raise invalid(f"{field} 长度不正确")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise invalid(f"{field} 含非法字符")
            draft[field] = value
        line = draft["retest_line"]
        if line is not None and (isinstance(line, bool) or not isinstance(line, int) or not 0 < line <= 9223372036854775807):
            raise invalid("retest_line 必须是范围内的正整数或 null")
        ratio = draft["admission_ratio"]
        if ratio is not None:
            if not isinstance(ratio, str):
                raise invalid("admission_ratio 必须是字符串或 null")
            ratio = ratio.strip()
            if len(ratio) > 32:
                raise invalid("admission_ratio 最多 32 字")
            try:
                ratio.encode("utf-8")
            except UnicodeEncodeError:
                raise invalid("admission_ratio 含非法字符")
            draft["admission_ratio"] = ratio or None
        source_id = draft["source_version_id"]
        if isinstance(source_id, bool) or not isinstance(source_id, int) or not 0 < source_id <= 9223372036854775807:
            raise invalid("source_version_id 必须是范围内的正整数")
        drafts.append(draft)
    pairs = [(draft["school_name"], draft["major_name"]) for draft in drafts]
    if len(set(pairs)) != len(pairs):
        raise invalid("items 包含重复的学校专业组合")
    refs: dict[tuple[str, str], dict] = {}
    for draft in drafts:
        source_ref = None
        try:
            source_ref = build_source_ref(actor, db, "knowledge_version", draft["source_version_id"])
        except AppError as exc:
            if exc.code != "NOT_FOUND":
                raise
        if source_ref is None or source_ref["scope"] != "campus" or not source_ref["usable"]:
            raise invalid("选校规则必须绑定可用的校园来源", "RULE_SOURCE_UNUSABLE")
        refs[(draft["school_name"], draft["major_name"])] = source_ref
    try:
        db.rollback()
        db_locks.begin_write_tx(db)
        if db.get_bind().dialect.name == "postgresql":
            db.execute(sql_text("SELECT id FROM track_school_rule FOR UPDATE"))
        replace_school_rules(db, drafts)
        final_rows = db.scalars(select(TrackSchoolRule).order_by(TrackSchoolRule.id)).all()
        items = [school_item(row, refs[(row.school_name, row.major_name)]) for row in final_rows]
        db.commit()
    except OperationalError as exc:
        db.rollback()
        if academic_service.is_lock_error(exc):
            raise conflict("选校规则正在并发更新，请稍后重试")
        raise
    except IntegrityError:
        db.rollback()
        raise invalid("选校规则必须绑定可用的校园来源", "RULE_SOURCE_UNUSABLE")
    except BaseException:
        db.rollback()
        raise
    return {"items": items}
