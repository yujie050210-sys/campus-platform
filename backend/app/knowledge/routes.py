"""学习资料：校园资料只读浏览，个人资料上传与删除。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Header, Request, Response, UploadFile
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_student, require_actor
from app.db.models import IngestionTask, DocumentVersion
from app.core.db import get_db
from app.core.errors import invalid
from app.core.resource_limits import ingestion_slot, read_upload, upload_limiter
from app.knowledge import service
from app.knowledge.sources import SOURCE_KINDS, build_source_ref

router = APIRouter(tags=["library"])


@router.get("/library")
def get_library(scope: str = "campus", actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    items = service.list_library(actor, db, scope)
    if scope == "campus":
        items = [item for item in items if item["published_count"] > 0]
    return {"scope": scope, "items": items}


@router.post("/personal-documents")
def upload_personal_document(
    response: Response,
    file: UploadFile = File(...),
    title: str = Form(default=""),
    category: str = Form(default="课程资料"),
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    upload_limiter.check(actor, db)
    with ingestion_slot():
        content = read_upload(file)
        use_async = bool(service.settings.redis_url.strip())
        response.status_code = 202 if use_async else 200
        return service.ingest_document(
            actor,
            db,
            filename=file.filename or "upload.txt",
            content=content,
            title=title or (file.filename or "未命名资料"),
            category=category,
            scope="personal",
            document_id=None,
            publisher="本人上传",
            source_url="",
            published_at=None,
            effective_at=None,
            expires_at=None,
            departments=[],
            grades=[],
            dispatch_async=use_async,
        )


@router.get("/personal-documents/tasks/{task_id}")
def personal_task(task_id: int, actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    from app.core.errors import not_found
    task = db.get(IngestionTask, task_id)
    version = db.get(DocumentVersion, task.version_id) if task else None
    if task is None or version is None:
        raise not_found(service._MISSING)
    service.require_owned_document(actor, db, version.document_id)
    return service.task_view(task, version)


@router.delete("/personal-documents/{document_id}")
def delete_personal_document(
    document_id: int,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    from app.core.db_locks import enter_user_write_tx
    enter_user_write_tx(db, actor.user_id)
    try:
        result = service.delete_personal_document(actor, db, document_id, idempotency_key)
        versions = [(v.id, v.file_path) for v in db.query(DocumentVersion).filter_by(document_id=document_id).all()]
        db.commit()
    except Exception:
        db.rollback()
        raise
    service.cleanup_document_files(db, actor.user_id, versions, via="inline")
    return result


@router.api_route("/library/{document_id}/file", methods=["GET", "HEAD"])
def pdf_file(document_id: int, request: Request, version: int | None = None,
             actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    from app.core.errors import AppError, not_found
    from app.core.redis_bus import get_bus

    service.require_pdf_file(actor, db, document_id, version)
    bus, now = get_bus(), service.clock.now().timestamp()
    key = ("pdf-file", actor.user_id)
    retry = bus.window_consume(key, limit=120, window_seconds=60, now=now)
    if retry:
        error = AppError("RATE_LIMITED", "文件请求过于频繁", 429)
        error.headers = {"Retry-After": str(retry)}
        raise error
    return service.pdf_response(actor, db, document_id, version, request)


@router.get("/library/meta")
def library_meta(actor: Actor = Depends(require_student)):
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
        "max_mb": service.settings.upload_max_mb,
    }


@router.get("/library/{document_id}")
def read_library_document(
    document_id: int,
    version: int | None = None,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    """阅读器：按适用性选版本，返回章节、段落定位与结构化版本差异。

    `?version=<version_id>` 可查看指定版本，阅读器顶部版本切换与版本差异共用此入口。
    """
    return service.get_reader_document(actor, db, document_id, version)


@router.get("/sources/{source_kind}/{source_id}")
def read_source_ref(
    source_kind: str,
    source_id: str,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    if source_kind not in SOURCE_KINDS:
        raise invalid("未知的来源类型")
    if not source_id.isascii() or not source_id.isdecimal() or not source_id.strip("0"):
        raise invalid("source_id 必须是十进制正整数")
    normalized_id = source_id.lstrip("0")
    if len(normalized_id) > 19 or int(normalized_id) > 9223372036854775807:
        from app.core.errors import not_found

        raise not_found()
    return build_source_ref(actor, db, source_kind, int(normalized_id))
