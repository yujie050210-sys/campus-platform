"""知识治理：上传、解析构建、审核发布、版本并存、授权与来源。"""
from __future__ import annotations

import hashlib
import json
import secrets
import shutil
from datetime import date
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.service import Actor, audit
from app.core.clock import clock, iso
from app.core.config import settings
from app.core.errors import AppError, conflict, invalid, not_found
from app.db.models import (
    Document,
    DocumentChunk,
    DocumentVersion,
    IngestionTask,
    Message,
    MessageCitation,
    Conversation,
)
from app.rag.chunking import split_document
from app.rag.embedding import provider
from app.rag.parsing import SUPPORTED, parse_document

MAX_ATTEMPTS = 3


def _json_list(raw: str) -> list[str]:
    try:
        value = json.loads(raw or "[]")
        return [str(v) for v in value] if isinstance(value, list) else []
    except json.JSONDecodeError:
        return []


def _parse_date(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise invalid("日期格式应为 YYYY-MM-DD") from exc


def version_view(version: DocumentVersion, document: Document | None = None) -> dict:
    return {
        "id": version.id,
        "document_id": version.document_id,
        "document_title": document.title if document else None,
        "version_no": version.version_no,
        "status": version.status,
        "publisher": version.publisher,
        "source_url": version.source_url,
        "file_name": version.file_name,
        "file_type": version.file_type,
        "published_at": version.published_at.isoformat() if version.published_at else None,
        "effective_at": version.effective_at.isoformat() if version.effective_at else None,
        "expires_at": version.expires_at.isoformat() if version.expires_at else None,
        "departments": _json_list(version.departments_json),
        "grades": _json_list(version.grades_json),
        "chunk_count": version.chunk_count,
        "embedding_dimension": version.embedding_dimension,
        "build_state": version.build_state,
        "needs_ocr": version.needs_ocr,
        "error_message": version.error_message,
        "withdraw_reason": version.withdraw_reason,
        "is_demo": version.is_demo,
        "created_at": iso(version.created_at),
        "updated_at": iso(version.updated_at),
    }


def document_view(db: Session, document: Document) -> dict:
    versions = db.scalars(
        select(DocumentVersion)
        .where(DocumentVersion.document_id == document.id)
        .order_by(DocumentVersion.version_no.desc())
    ).all()
    published = [v for v in versions if v.status == "published"]
    latest = versions[0] if versions else None
    return {
        "id": document.id,
        "title": document.title,
        "category": document.category,
        "scope": document.scope,
        "status": document.status,
        "is_demo": document.is_demo,
        "created_at": iso(document.created_at),
        "version_count": len(versions),
        "published_count": len(published),
        "latest_version": version_view(latest, document) if latest else None,
        "versions": [version_view(v, document) for v in versions],
        "available_scopes": [
            {"version_no": v.version_no, "departments": _json_list(v.departments_json), "grades": _json_list(v.grades_json)}
            for v in published
        ],
    }


def ingest_document(
    actor: Actor,
    db: Session,
    *,
    filename: str,
    content: bytes,
    title: str,
    category: str,
    scope: str,
    document_id: int | None,
    publisher: str,
    source_url: str,
    published_at: str | None,
    effective_at: str | None,
    expires_at: str | None,
    departments: list[str],
    grades: list[str],
) -> dict:
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        raise invalid("仅支持文本 PDF、DOCX、Markdown、TXT 文件")
    if len(content) > settings.upload_max_bytes:
        raise invalid(f"文件超过 {settings.upload_max_mb} MB 上限")
    if not content:
        raise invalid("文件为空")

    file_hash = hashlib.sha256(content).hexdigest()
    duplicate = db.scalar(select(DocumentVersion).where(DocumentVersion.file_hash == file_hash))
    if duplicate is not None:
        raise AppError(
            "DUPLICATE_FILE",
            "该文件已上传过，请查看已有文档",
            409,
            {"document_id": duplicate.document_id, "version_id": duplicate.id},
        )

    if document_id:
        document = db.get(Document, document_id)
        if document is None or document.scope != scope:
            raise not_found("文档不存在")
        if scope == "personal" and document.owner_id != actor.user_id:
            raise not_found("文档不存在")
        if scope == "campus":
            from app.auth.service import require_admin

            require_admin(actor)
    else:
        if scope == "campus":
            from app.auth.service import require_admin

            require_admin(actor)
        document = Document(
            title=title.strip()[:200] or Path(filename).stem,
            category=category or "综合",
            scope=scope,
            owner_id=actor.user_id if scope == "personal" else None,
            is_demo="演示" in title or "演示" in filename,
        )
        db.add(document)
        db.flush()

    version_no = (
        db.scalar(select(func.max(DocumentVersion.version_no)).where(DocumentVersion.document_id == document.id)) or 0
    ) + 1

    storage_name = f"{secrets.token_hex(12)}{suffix}"
    storage_path = Path(settings.file_storage_root) / storage_name
    storage_path.parent.mkdir(parents=True, exist_ok=True)
    storage_path.write_bytes(content)

    version = DocumentVersion(
        document_id=document.id,
        version_no=version_no,
        status="processing",
        file_name=filename[:255],
        file_path=str(storage_path),
        file_hash=file_hash,
        file_type=suffix.lstrip("."),
        publisher=publisher or ("本人上传" if scope == "personal" else "重庆文理学院"),
        source_url=source_url or "",
        published_at=_parse_date(published_at),
        effective_at=_parse_date(effective_at),
        expires_at=_parse_date(expires_at),
        departments_json=json.dumps(departments, ensure_ascii=False),
        grades_json=json.dumps(grades, ensure_ascii=False),
        build_state="running",
        uploaded_by=actor.user_id,
        is_demo=document.is_demo,
    )
    db.add(version)
    db.flush()

    task = IngestionTask(version_id=version.id, stage="parse", status="running", attempt=1)
    db.add(task)
    db.commit()

    _build(version.id, task.id, db)
    db.refresh(version)
    return {"document": document_view(db, document), "version": version_view(version, document)}


def _build(version_id: int, task_id: int, db: Session) -> None:
    version = db.get(DocumentVersion, version_id)
    task = db.get(IngestionTask, task_id)
    if version is None or task is None:
        return
    lease = secrets.token_hex(8)
    task.lease_token = lease
    task.status = "running"
    db.commit()

    try:
        parsed = parse_document(Path(version.file_path), version.file_type)
        if parsed.needs_ocr:
            raise AppError("OCR_REQUIRED", "该 PDF 无可提取文本，需要 OCR，当前版本不支持", 422)
        chunks = split_document(parsed)
        if not chunks:
            raise AppError("EMPTY_DOCUMENT", "未能从文件中提取到可检索内容", 422)

        db.query(DocumentChunk).filter(DocumentChunk.version_id == version.id).delete()
        vectors = provider.embed([f"{c['heading_path']}\n{c['content']}" for c in chunks])
        for chunk, vector in zip(chunks, vectors):
            db.add(
                DocumentChunk(
                    version_id=version.id,
                    chunk_index=chunk["chunk_index"],
                    content=chunk["content"],
                    heading_path=chunk["heading_path"],
                    locator_json=json.dumps(chunk["locator"], ensure_ascii=False),
                    content_hash=chunk["content_hash"],
                    embedding_json=json.dumps(vector),
                )
            )
        version.chunk_count = len(chunks)
        version.embedding_dimension = provider.dimension
        version.build_state = "succeeded"
        version.status = "ready"
        version.error_message = ""
        task.stage = "done"
        task.status = "succeeded"
        task.progress = 1.0
        task.lease_token = None
    except AppError as exc:
        _fail(version, task, exc.message)
        db.commit()
        raise
    except Exception as exc:  # noqa: BLE001 - 失败原因需可诊断但不得泄漏堆栈
        _fail(version, task, f"解析失败：{type(exc).__name__}")
        db.commit()
        raise AppError("BUILD_FAILED", "文档解析失败，请检查文件格式后重试", 422) from exc

    db.add(
        __import__("app.db.models", fromlist=["AuditLog"]).AuditLog(
            actor_id=version.uploaded_by, action="document.built", target_type="version", target_id=version.id
        )
    )
    db.commit()


def _fail(version: DocumentVersion, task: IngestionTask, message: str) -> None:
    version.status = "failed"
    version.build_state = "failed"
    version.error_message = message[:400]
    task.status = "failed"
    task.stage = "failed"
    task.error_message = message[:400]
    task.lease_token = None


def retry_build(actor: Actor, db: Session, version_id: int) -> dict:
    version = db.get(DocumentVersion, version_id)
    if version is None:
        raise not_found("版本不存在")
    task = db.scalar(
        select(IngestionTask).where(IngestionTask.version_id == version.id).order_by(IngestionTask.id.desc())
    )
    if task is None:
        raise not_found("构建任务不存在")
    if task.attempt >= MAX_ATTEMPTS:
        raise conflict(f"已达到 {MAX_ATTEMPTS} 次执行上限，请修正文件后重新上传", "RETRY_LIMIT")
    if task.status == "running":
        raise conflict("任务正在构建中", "TASK_RUNNING")
    task.attempt += 1
    task.status = "running"
    version.status = "processing"
    version.build_state = "running"
    audit(db, actor.user_id, "document.retry", "version", version.id)
    db.commit()
    _build(version.id, task.id, db)
    db.refresh(version)
    return version_view(version)


def publish_version(
    actor: Actor, db: Session, version_id: int, replaces: list[int], expected_version: int | None = None
) -> dict:
    version = db.get(DocumentVersion, version_id)
    if version is None:
        raise not_found("版本不存在")
    if version.status != "ready":
        raise conflict("只有待审核版本可以发布", "INVALID_STATE")
    if version.build_state != "succeeded" or version.chunk_count <= 0:
        raise conflict("构建未成功，不能发布", "BUILD_NOT_READY")
    if expected_version is not None and expected_version != version.version_no:
        raise conflict("版本状态已变化，请刷新后重新确认", "VERSION_CONFLICT")
    if version.effective_at and version.expires_at and version.effective_at > version.expires_at:
        raise invalid("生效日期不能晚于失效日期")

    replaced: list[int] = []
    for target_id in replaces:
        target = db.get(DocumentVersion, target_id)
        if target is None or target.document_id != version.document_id:
            raise invalid("只能替代同一逻辑文档的版本")
        if target.id == version.id:
            continue
        if target.status != "published":
            continue
        target.status = "withdrawn"
        target.withdraw_reason = f"已被版本 {version.version_no} 替代"
        replaced.append(target.id)

    version.status = "published"
    version.published_at = version.published_at or clock.local_date()
    audit(db, actor.user_id, "version.published", "version", version.id, json.dumps({"replaces": replaced}))
    db.commit()
    document = db.get(Document, version.document_id)
    return {"version": version_view(version, document), "replaced_ids": replaced}


def withdraw_version(actor: Actor, db: Session, version_id: int, reason: str) -> dict:
    version = db.get(DocumentVersion, version_id)
    if version is None:
        raise not_found("版本不存在")
    if version.status != "published":
        raise conflict("只有已发布版本可以下架", "INVALID_STATE")
    if not reason.strip():
        raise invalid("请填写下架原因")
    version.status = "withdrawn"
    version.withdraw_reason = reason.strip()[:300]
    audit(db, actor.user_id, "version.withdrawn", "version", version.id, json.dumps({"reason": reason}))
    db.commit()
    return version_view(version, db.get(Document, version.document_id))


def resolve_access(actor: Actor, db: Session, scope: str, document_ids: list[int] | None = None) -> dict:
    today = clock.local_date()
    rows = db.execute(
        select(DocumentVersion, Document)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(DocumentVersion.status == "published", Document.status == "active")
    ).all()

    usable: list[int] = []
    blocked: list[dict] = []
    versions: list[dict] = []
    requires_condition = False

    for version, document in rows:
        if document.scope != scope:
            continue
        if document_ids and document.id not in document_ids:
            continue
        if scope == "personal" and document.owner_id != actor.user_id:
            continue
        if version.effective_at and version.effective_at > today:
            continue
        if version.expires_at and version.expires_at < today:
            continue
        departments = _json_list(version.departments_json)
        grades = _json_list(version.grades_json)
        dept_ok = not departments or actor.department in departments
        grade_ok = not grades or actor.grade in grades
        applies = dept_ok and grade_ok
        missing_condition = (departments and not actor.department) or (grades and not actor.grade)
        if missing_condition and version.document_id not in {b["document_id"] for b in blocked}:
            requires_condition = True
        versions.append(
            {
                "id": version.id,
                "document_id": document.id,
                "title": document.title,
                "version_no": version.version_no,
                "publisher": version.publisher,
                "departments": departments,
                "grades": grades,
                "effective_at": version.effective_at.isoformat() if version.effective_at else None,
                "expires_at": version.expires_at.isoformat() if version.expires_at else None,
                "applies": applies,
                "is_demo": document.is_demo,
            }
        )
        if applies:
            usable.append(version.id)
        else:
            blocked.append(
                {
                    "id": version.id,
                    "document_id": document.id,
                    "title": document.title,
                    "reason": "department_mismatch" if not dept_ok else "grade_mismatch",
                }
            )

    return {
        "scope": scope,
        "resolved_at": iso(clock.now()),
        "versions": versions,
        "usable_version_ids": usable,
        "blocked": blocked,
        "requires_condition": requires_condition,
        "has_restricted_versions": any(v["departments"] or v["grades"] for v in versions),
    }


def get_source(actor: Actor, db: Session, citation_id: int) -> dict:
    citation = db.get(MessageCitation, citation_id)
    if citation is None:
        raise not_found("来源不存在")
    message = db.get(Message, citation.message_id)
    if message is None:
        raise not_found("来源不存在")
    conversation = db.get(Conversation, message.conversation_id)
    if conversation is None or conversation.user_id != actor.user_id:
        raise not_found("来源不存在")

    version = db.get(DocumentVersion, citation.version_id)
    document = db.get(Document, version.document_id) if version else None
    accessible = True
    state = "available"
    if document is None or version is None:
        accessible = False
        state = "deleted"
    elif document.scope == "personal":
        if document.owner_id != actor.user_id or document.status != "active":
            accessible = False
            state = "deleted"
    elif version.status == "withdrawn":
        state = "withdrawn"
    elif version.effective_at and version.effective_at > clock.local_date():
        state = "not_effective"

    locator = json.loads(citation.locator_snapshot or "{}")
    return {
        "citation_id": citation.id,
        "citation_no": citation.citation_no,
        "title": citation.title_snapshot,
        "publisher": citation.publisher_snapshot,
        "version_no": citation.version_no_snapshot,
        "scope": citation.scope_snapshot,
        "locator": locator,
        "locator_text": format_locator(locator, document.title if document else ""),
        # 已删除的私人资料不得再从答案快照重新暴露原文
        "quote": citation.quote_snapshot if accessible else "",
        "accessible": accessible,
        "state": state,
        "withdrawn_reason": version.withdraw_reason if version else "",
        "departments": _json_list(version.departments_json) if version else [],
        "grades": _json_list(version.grades_json) if version else [],
        "is_demo": document.is_demo if document else False,
    }


def format_locator(locator: dict, title: str = "") -> str:
    """定位文本只说明「在哪」，标题与发布单位由调用方另列，避免重复堆叠。"""
    kind = locator.get("type")
    if kind == "page":
        return f"第 {locator.get('page')} 页"
    if kind in {"paragraph", "section"}:
        heading = (locator.get("heading_path") or "").strip()
        if title and heading.startswith(title):
            heading = heading[len(title) :].strip(" /·")
        label = "章节" if kind == "section" else "段落"
        parts = [part for part in (heading, f"{label} #{locator.get('paragraph')}") if part]
        return " · ".join(parts) or "定位未提供"
    return "定位未提供"


def list_library(actor: Actor, db: Session, scope: str) -> list[dict]:
    stmt = select(Document).where(Document.scope == scope, Document.status == "active")
    if scope == "personal":
        stmt = stmt.where(Document.owner_id == actor.user_id)
    documents = db.scalars(stmt.order_by(Document.created_at.desc())).all()
    return [document_view(db, d) for d in documents]


def delete_personal_document(actor: Actor, db: Session, document_id: int, key: str | None) -> dict:
    from app.core.idempotency import remember, replay

    payload = {"document_id": document_id}
    cached = replay(db, key, actor.user_id, "personal.delete", payload)
    if cached:
        return cached
    document = db.get(Document, document_id)
    if document is None or document.scope != "personal" or document.owner_id != actor.user_id:
        raise not_found("资料不存在或已不可访问")

    document.status = "deleted"
    versions = db.scalars(select(DocumentVersion).where(DocumentVersion.document_id == document.id)).all()
    for version in versions:
        version.status = "deleted"
        db.query(DocumentChunk).filter(DocumentChunk.version_id == version.id).delete()
        path = Path(version.file_path)
        if path.exists():
            try:
                path.unlink()
            except OSError:
                pass
    audit(db, actor.user_id, "personal.deleted", "document", document.id)
    result = {"ok": True, "document_id": document.id, "deleted_versions": len(versions)}
    remember(db, key, actor.user_id, "personal.delete", payload, result)
    db.commit()
    return result


def admin_overview(db: Session) -> dict:
    today = clock.local_date()
    from app.db.models import Feedback, IngestionTask

    documents = db.scalar(select(func.count(Document.id)).where(Document.scope == "campus")) or 0
    published = (
        db.scalar(
            select(func.count(DocumentVersion.id))
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.status == "published", Document.scope == "campus")
        )
        or 0
    )
    ready = (
        db.scalar(
            select(func.count(DocumentVersion.id))
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.status == "ready", Document.scope == "campus")
        )
        or 0
    )
    failed_tasks = db.scalar(select(func.count(IngestionTask.id)).where(IngestionTask.status == "failed")) or 0
    pending_feedback = db.scalar(select(func.count(Feedback.id)).where(Feedback.status != "resolved")) or 0
    conversations = (
        db.scalar(select(func.count(Conversation.id)).where(Conversation.scope == "campus")) or 0
    )
    return {
        "date": today.isoformat(),
        "documents": documents,
        "published_versions": published,
        "pending_versions": ready,
        "failed_tasks": failed_tasks,
        "pending_feedback": pending_feedback,
        "campus_conversations": conversations,
        "metric_note": "统计口径：文档=逻辑文档数；版本=已发布版本数；与今日数不混排。",
    }
