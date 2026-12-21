"""知识治理：上传、解析构建、审核发布、版本并存、授权与来源。"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
import logging
import threading
from collections import OrderedDict
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import func, select, update, delete, text
from sqlalchemy.orm import Session

from app.auth.service import Actor, audit, effective_school_id
from app.core import db_locks
from app.core.clock import clock, iso
from app.db.models import User
from app.core.config import settings
from app.core.errors import AppError, conflict, invalid, not_found
from app.core.storage import storage
from app.core.upload_guard import guard_general_upload
from app.db.models import (
    Document,
    DocumentChunk,
    DocumentSection,
    DocumentCrossRef,
    DocumentVersion,
    IngestionTask,
    Message,
    MessageCitation,
    Conversation,
    School,
    CitationClickLog,
)
from app.knowledge.sources import (citation_source_projection,
                                   knowledge_access_reason, require_knowledge_boundary,
                                   version_applies as _version_applies)
from app.rag.chunking import split_hierarchy
from app.rag.embedding import provider, get_embedding_provider, format_pgvector
from app.rag.tokenizer import tokenize_for_fts
from app.rag.parsing import PDF_MAX_PAGES, SUPPORTED, parse_document, pdf_page_count, require_complete_document
from app.core.resource_limits import serialized_ingestion

MAX_ATTEMPTS = 3
SCOPES = ("campus", "personal")
_MISSING = "该记录不存在或已不可访问"


def require_owned_document(actor: Actor, db: Session, document_id: int) -> Document:
    """个人资料归属边界：非本人、非个人域、非 active 一律同一 404。"""
    document = db.get(Document, document_id)
    if (
        document is None
        or document.scope != "personal"
        or document.owner_id != actor.user_id
        or document.status != "active"
    ):
        raise not_found(_MISSING)
    return document


def require_campus_version(actor: Actor, db: Session, version_id: int) -> DocumentVersion:
    """管理端版本只处理校园对象；个人 ID 与不存在 ID 返回同一个 404。"""
    from app.auth.service import require_admin

    require_admin(actor)
    version = db.get(DocumentVersion, version_id, populate_existing=True)
    document = db.get(Document, version.document_id, populate_existing=True) if version is not None else None
    if version is None or document is None or document.scope != "campus":
        raise not_found(_MISSING)
    require_knowledge_boundary(actor, document)
    if document.status != "active" or version.status == "deleted":
        raise not_found(_MISSING)
    return version


def _require_scope(scope: str) -> str:
    if scope not in SCOPES:
        from app.core.errors import invalid

        raise invalid("未知的资料范围")
    return scope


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
        "source_url": version.source_url if version.status != "withdrawn" else None,
        "file_name": version.file_name if version.status != "withdrawn" else None,
        "file_type": version.file_type if version.status != "withdrawn" else None,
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


def document_view(db: Session, document: Document, *, versions: list[DocumentVersion] | None = None) -> dict:
    if versions is None:
        versions = db.scalars(
            select(DocumentVersion)
            .where(DocumentVersion.document_id == document.id)
            .order_by(DocumentVersion.version_no.desc(), DocumentVersion.id.desc())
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


_TITLE_NOISE = re.compile(r"[（(【\[].*?[)）】\]]")


def _heading_core(text: str) -> str:
    """去掉括号补充说明，用来判断标题路径的第一段是不是文档标题。"""
    return _TITLE_NOISE.sub("", text or "").strip()


def _section_heading(heading_path: str, title: str) -> str:
    """章节标题去掉文档标题前缀，避免阅读器里每节都重复书名。

    同一逻辑文档的不同版本可能使用不同的 H1（例如「2024 级修订」），
    因此按「标题核心词」判断，而不是精确匹配 document.title。
    """
    heading = (heading_path or "").strip()
    parts = [part.strip() for part in heading.split(" / ") if part.strip()]
    if len(parts) >= 2:
        core_first = _heading_core(parts[0])
        core_title = _heading_core(title)
        if core_first and core_title and (
            core_first == core_title
            or core_first.startswith(core_title)
            or core_title.endswith(core_first)
        ):
            parts = parts[1:]
    return " / ".join(parts) or "正文"


def _overlap_length(previous: str, current: str, limit: int = 120, minimum: int = 30) -> int:
    """相邻片段有 80 字重叠，阅读时去掉重复尾巴；小于 30 字不裁，避免误伤正常复述。"""
    upper = min(len(previous), len(current), limit)
    for size in range(upper, minimum - 1, -1):
        if previous.endswith(current[:size]):
            return size
    return 0


def _applies_reason(actor: Actor, version: DocumentVersion, today: date) -> str:
    reasons: list[str] = []
    if version.effective_at and version.effective_at > today:
        reasons.append(f"自 {version.effective_at.isoformat()} 起生效")
    if version.expires_at and version.expires_at < today:
        reasons.append(f"已于 {version.expires_at.isoformat()} 失效")
    departments = _json_list(version.departments_json)
    if departments and actor.department not in departments:
        reasons.append("仅适用于 " + "、".join(departments))
    grades = _json_list(version.grades_json)
    if grades and actor.grade not in grades:
        reasons.append("仅适用于 " + "、".join(grades))
    return "；".join(reasons)


def _diff_value(version: DocumentVersion, key: str) -> str:
    if key in {"effective_at", "expires_at"}:
        value = getattr(version, key)
        return value.isoformat() if value else "未设置"
    if key in {"departments", "grades"}:
        values = _json_list(getattr(version, f"{key}_json"))
        return "、".join(values) if values else "不限"
    if key == "chunk_count":
        return f"{version.chunk_count} 个片段"
    return str(getattr(version, key) or "未设置")


DIFF_FIELDS = (
    ("publisher", "发布单位"),
    ("effective_at", "生效日期"),
    ("expires_at", "失效日期"),
    ("departments", "适用院系"),
    ("grades", "适用年级"),
    ("chunk_count", "片段数"),
)


def _version_diff(previous: DocumentVersion, current: DocumentVersion) -> list[dict]:
    """只比较结构化字段，不做全文 diff（见交接文档第 5.4 节第 14 条）。"""
    changes: list[dict] = []
    for key, label in DIFF_FIELDS:
        old = _diff_value(previous, key)
        new = _diff_value(current, key)
        if old != new:
            changes.append({"field": label, "old": old, "new": new})
    return changes


def _readable_versions(actor: Actor, db: Session, document_id: int) -> tuple[Document, list[DocumentVersion]]:
    document = db.get(Document, document_id, populate_existing=True)
    if document is None:
        raise not_found(_MISSING)
    require_knowledge_boundary(actor, document)
    rows = db.scalars(select(DocumentVersion).where(DocumentVersion.document_id == document.id)
                      .execution_options(populate_existing=True)).all()
    today = clock.local_date()
    versions = [version for version in rows
                if knowledge_access_reason(actor, db, document, version, today=today) is None]
    versions.sort(key=lambda version: (version.version_no, version.id), reverse=True)
    return document, versions


def get_reader_document(
    actor: Actor, db: Session, document_id: int, version_id: int | None = None
) -> dict:
    """阅读器数据：按适用性选版本，按标题路径聚合章节，片段即段落。"""
    document, versions = _readable_versions(actor, db, document_id)
    if not versions:
        raise not_found(_MISSING)

    today = clock.local_date()
    selected: DocumentVersion | None = None
    if version_id is not None:
        selected = next((item for item in versions if item.id == version_id), None)
        if selected is None:
            raise not_found(_MISSING)
    else:
        selected = versions[0]

    chunks = db.scalars(
        select(DocumentChunk)
        .where(DocumentChunk.version_id == selected.id)
        .order_by(DocumentChunk.chunk_index)
    ).all()

    cited_counts: dict[int, int] = {}
    if chunks:
        rows = db.execute(
            select(MessageCitation.chunk_id, func.count(MessageCitation.id))
            .where(MessageCitation.chunk_id.in_([chunk.id for chunk in chunks]))
            .group_by(MessageCitation.chunk_id)
        ).all()
        cited_counts = {chunk_id: count for chunk_id, count in rows}

    sections: list[dict] = []
    section_by_key: dict[str, dict] = {}
    previous_key = ""
    previous_text = ""
    for chunk in chunks:
        locator = json.loads(chunk.locator_json or "{}")
        key = chunk.heading_path or ""
        if key != previous_key:
            previous_key = key
            previous_text = ""
        text = chunk.content.strip()
        overlap = _overlap_length(previous_text, text) if previous_text else 0
        if overlap:
            text = text[overlap:].strip()
        previous_text = chunk.content.strip()
        if not text:
            continue
        section = section_by_key.get(key)
        if section is None:
            section = {
                "id": f"s{len(sections) + 1}",
                "heading": _section_heading(chunk.heading_path, document.title),
                "paragraphs": [],
            }
            section_by_key[key] = section
            sections.append(section)
        cited = cited_counts.get(chunk.id, 0)
        section["paragraphs"].append(
            {
                "id": chunk.id,
                "section_id": chunk.section_id,
                "text": text,
                "page": locator.get("page"),
                "locator": locator,
                "locator_text": format_locator(locator, document.title),
                "cited": cited,
                "hit": cited > 0,
            }
        )

    previous_version = next((item for item in versions if item.version_no < selected.version_no), None)

    return {
        "id": document.id,
        "title": document.title,
        "category": document.category,
        "scope": document.scope,
        "is_demo": document.is_demo,
        "applies": _version_applies(actor, selected),
        "applies_reason": _applies_reason(actor, selected, today),
        "version": {**version_view(selected, document), **pdf_metadata(selected)},
        "versions": [
            {
                "id": item.id,
                "version_no": item.version_no,
                "status": item.status,
                "effective_at": item.effective_at.isoformat() if item.effective_at else None,
                "departments": _json_list(item.departments_json),
                "grades": _json_list(item.grades_json),
                "chunk_count": item.chunk_count,
            }
            for item in sorted(versions, key=lambda current: current.version_no)
        ],
        "previous_version_no": previous_version.version_no if previous_version else None,
        "version_changes": _version_diff(previous_version, selected) if previous_version else [],
        "sections": sections,
        "paragraph_count": len(chunks),
        "notice": "" if chunks else "该版本尚未完成解析，暂无可阅读正文。",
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
    dispatch_async: bool = False,
) -> dict:
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        raise invalid("仅支持文本 PDF、DOCX、Markdown、TXT 文件")
    if len(content) > settings.upload_max_bytes:
        raise invalid(f"文件超过 {settings.upload_max_mb} MB 上限")
    if not content:
        raise invalid("文件为空")
    _require_scope(scope)

    # 先授权目标文档（含追加版本），再做任何可能暴露对象 ID 的查重。
    if document_id:
        if scope == "personal":
            document = require_owned_document(actor, db, document_id)
        else:
            from app.auth.service import require_admin

            require_admin(actor)
            document = db.get(Document, document_id)
            if document is None or document.scope != "campus" or document.status != "active":
                raise not_found(_MISSING)
            require_knowledge_boundary(actor, document)
    else:
        document = None
        if scope == "campus":
            from app.auth.service import require_admin

            require_admin(actor)

    guard_general_upload(suffix, content)
    # Validate dates before either database creation or file storage.
    published_at, effective_at, expires_at = (_parse_date(v) for v in (published_at, effective_at, expires_at))

    file_hash = hashlib.sha256(content).hexdigest()
    duplicate_stmt = (
        select(DocumentVersion)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            DocumentVersion.file_hash == file_hash,
            Document.scope == scope,
            Document.owner_id == (actor.user_id if scope == "personal" else None),
        )
        .order_by(DocumentVersion.id)
    )
    if scope == "campus":
        duplicate_stmt = duplicate_stmt.where(Document.school_id == effective_school_id(actor))
    duplicate = db.scalar(duplicate_stmt)
    if duplicate is not None:
        raise AppError(
            "DUPLICATE_FILE",
            "该文件已上传过，请查看已有文档",
            409,
            {"document_id": duplicate.document_id, "version_id": duplicate.id},
        )

    if document is None:
        document = Document(
            title=title.strip()[:200] or Path(filename).stem,
            category=category or "综合",
            scope=scope,
            school_id=effective_school_id(actor) if scope == "campus" else None,
            owner_id=actor.user_id if scope == "personal" else None,
            is_demo=bool(db.get(User, actor.user_id).workspace_is_demo),
        )
        db.add(document)
        db.flush()

    version_no = (
        db.scalar(select(func.max(DocumentVersion.version_no)).where(DocumentVersion.document_id == document.id)) or 0
    ) + 1

    key = storage.put_bytes(content, suffix=suffix)
    version = DocumentVersion(
        document_id=document.id,
        version_no=version_no,
        status="processing",
        file_name=filename[:255],
        file_path=key,
        file_hash=file_hash,
        file_type=suffix.lstrip("."),
        publisher=publisher or ("本人上传" if scope == "personal" else "重庆文理学院"),
        source_url=source_url or "",
        published_at=_parse_date(published_at),
        effective_at=_parse_date(effective_at),
        expires_at=_parse_date(expires_at),
        departments_json=json.dumps(departments, ensure_ascii=False),
        grades_json=json.dumps(grades, ensure_ascii=False),
        build_state="queued",
        uploaded_by=actor.user_id,
        is_demo=document.is_demo,
    )
    db.add(version)
    db.flush()

    task = IngestionTask(version_id=version.id, stage="queued", status="queued", attempt=0, progress=0.0)
    db.add(task)
    db.commit()

    _dispatch(db, task.id, dispatch_async)
    db.refresh(version)
    db.refresh(task)
    return {"document": document_view(db, document), "version": version_view(version, document),
            "task_id": task.id, "task": task_view(task, version)}


def task_view(task: IngestionTask, version: DocumentVersion | None = None) -> dict:
    return {"id": task.id, "version_id": task.version_id, "stage": task.stage,
            "status": task.status, "attempt": task.attempt, "progress": task.progress,
            "error_message": task.error_message, "updated_at": iso(task.updated_at),
            "can_retry": task.status in ("failed", "dead_letter") and
                (version is None or version.status not in ("published", "withdrawn", "deleted")),
            "is_dead_letter": task.status == "dead_letter"}


def _enqueue_task(task_id: int) -> None:
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from arq.connections import RedisSettings, create_pool

    async def enqueue():
        config = RedisSettings.from_dsn(settings.redis_url.strip())
        config.conn_retries = 0
        config.conn_timeout = 1
        pool = await create_pool(config)
        try:
            await pool.enqueue_job("ingest_document_version", task_id,
                                   _job_id=f"ingest:task:{task_id}:{secrets.token_hex(4)}")
        finally:
            await pool.aclose()
    # Upload routes may already have an event loop. Keep Redis connections in
    # their own short-lived loop rather than nesting asyncio.run in that loop.
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(lambda: asyncio.run(enqueue())).result()


def _dispatch(db: Session, task_id: int, asynchronous: bool) -> None:
    if not asynchronous:
        task = db.get(IngestionTask, task_id)
        _build(task.version_id, task_id, db)
        return
    try:
        _enqueue_task(task_id)
    except Exception as exc:
        db.rollback()
        task = db.get(IngestionTask, task_id)
        result = db.execute(update(IngestionTask).where(
            IngestionTask.id == task_id, IngestionTask.status == "queued", IngestionTask.attempt == 0,
        ).values(status="failed", stage="failed", error_message=f"DISPATCH_FAILED: {type(exc).__name__}",
                 lease_token=None, lease_expires_at=None))
        if result.rowcount == 1:
            db.execute(update(DocumentVersion).where(
                DocumentVersion.id == task.version_id,
                DocumentVersion.status.not_in(("deleted", "withdrawn", "published")),
            ).values(status="failed", build_state="failed", error_message=f"DISPATCH_FAILED: {type(exc).__name__}"))
        db.commit()


def _stage(db: Session, task_id: int, lease: str, stage: str, progress: float) -> bool:
    now = clock.now().replace(tzinfo=None)
    result = db.execute(update(IngestionTask).where(
        IngestionTask.id == task_id, IngestionTask.status == "running", IngestionTask.lease_token == lease,
    ).values(stage=stage, progress=progress, lease_expires_at=now + timedelta(seconds=360), updated_at=now))
    db.commit()
    return result.rowcount == 1


def _reference_candidates(db: Session, document: Document, chunks: list[dict]) -> list[dict]:
    result = []
    for chunk in chunks:
        for reference in chunk["cross_refs"]:
            stmt = select(Document).where(Document.title == reference["target_doc_title"],
                                           Document.scope == document.scope, Document.status == "active")
            stmt = stmt.where(Document.owner_id == document.owner_id) if document.scope == "personal" else stmt.where(Document.school_id == document.school_id)
            target = db.scalar(stmt.order_by(Document.id))
            result.append({**reference, "chunk_index": chunk["chunk_index"], "school_id": document.school_id,
                           "resolved_doc_id": target.id if target else None})
    return result


def validate_build(parsed, file_type):
    """Commit-free hierarchy validation shared by uploads and offline packages."""
    require_complete_document(parsed, file_type)
    sections, chunks = split_hierarchy(parsed)
    if not chunks:
        raise AppError('EMPTY_DOCUMENT', '未能从文件中提取到可检索内容', 422)
    if file_type == 'pdf':
        pages = {c['locator'].get('page') for c in chunks if c['content'].strip()}
        if pages != set(range(1, parsed.page_count + 1)):
            raise AppError('DOCUMENT_INCOMPLETE', 'PDF 分块未覆盖全部页面', 422)
    return sections, chunks


def embedding_inputs(chunks):
    return [chr(10).join((c['heading_path'], c['locator'].get('table_header', ''), c['content'])) for c in chunks]


def write_build_index(db, version_id, sections, chunks, vectors, candidates):
    """Flush native index rows; transaction and version lifecycle belong to caller."""
    parents, children = {}, {}
    for section in sections:
        row = DocumentSection(version_id=version_id, section_index=section['section_index'], content=section['content'],
            heading_path=section['heading_path'], locator_json=json.dumps(section['locator'], ensure_ascii=False), char_count=section['char_count'])
        db.add(row); db.flush(); parents[section['section_index']] = row.id
    for chunk, vector in zip(chunks, vectors):
        row = DocumentChunk(version_id=version_id, chunk_index=chunk['chunk_index'], section_id=parents[chunk['section_index']],
            span_start=chunk['span_start'], span_end=chunk['span_end'], content=chunk['content'], heading_path=chunk['heading_path'],
            locator_json=json.dumps(chunk['locator'], ensure_ascii=False), content_hash=chunk['content_hash'], embedding_json=json.dumps(vector))
        db.add(row); db.flush(); children[chunk['chunk_index']] = row.id
        if db.get_bind().dialect.name == 'postgresql':
            db.execute(text("UPDATE document_chunk SET embedding_vec=CAST(:vec AS vector), search_tsv=to_tsvector('simple',:tokens) WHERE id=:id"),
                {'vec': format_pgvector(vector), 'tokens': tokenize_for_fts(chunk['content']), 'id': row.id})
    for reference in candidates:
        values = dict(reference)
        index = values.pop('chunk_index')
        db.add(DocumentCrossRef(from_version_id=version_id, from_chunk_id=children[index], **values))


@serialized_ingestion
def _build(version_id: int, task_id: int, db: Session, *, lease: str | None = None, worker: bool = False) -> bool:
    if lease is None:
        from app.rag.ingest_worker import claim_task
        lease = claim_task(db, task_id)
    if not lease:
        return False
    version = db.get(DocumentVersion, version_id)
    task = db.get(IngestionTask, task_id)
    if version is None or task is None:
        return False
    stage = "parse"
    needs_ocr = False
    try:
        if version.status in ("published", "withdrawn", "deleted"):
            raise AppError("INVALID_VERSION_STATE", "版本已不可构建", 409)
        parsed = parse_document(storage.resolve(version.file_path), version.file_type)
        needs_ocr = parsed.needs_ocr
        require_complete_document(parsed, version.file_type)
        if not _stage(db, task_id, lease, "chunk", .55):
            return False
        stage = "chunk"
        sections, chunks = validate_build(parsed, version.file_type)
        document = db.get(Document, version.document_id)
        candidates = _reference_candidates(db, document, chunks)
        if not _stage(db, task_id, lease, "index", .80):
            return False
        stage = "index"
        embedding = get_embedding_provider()
        vectors = embedding.embed(embedding_inputs(chunks))
        if len(vectors) != len(chunks):
            raise ValueError("embedding count mismatch")

        # All expensive work finished. Discard read state before USER -> TASK
        # -> VERSION locks; PG must serialize ready with Wiki source validation.
        from app.core import db_locks
        document_id, document_scope, document_owner = document.id, document.scope, document.owner_id
        db.rollback()
        db_locks.begin_write_tx(db)
        if document_scope == "personal":
            db_locks.lock_sync_domain(db, document_owner)
        document = db.get(Document, document_id, populate_existing=True)
        task = db.scalar(select(IngestionTask).where(IngestionTask.id == task_id).with_for_update().execution_options(populate_existing=True))
        version = db.scalar(select(DocumentVersion).where(DocumentVersion.id == version_id).with_for_update().execution_options(populate_existing=True))
        if (document is None or document.status != "active" or document.scope != document_scope
                or document.owner_id != document_owner or task is None or version is None
                or task.version_id != version_id or version.document_id != document_id
                or task.status != "running" or task.lease_token != lease
                or version.status in ("deleted", "withdrawn", "published")):
            db.rollback()
            return False
        db.execute(delete(DocumentCrossRef).where(DocumentCrossRef.from_version_id == version_id))
        db.execute(delete(DocumentChunk).where(DocumentChunk.version_id == version_id))
        db.execute(delete(DocumentSection).where(DocumentSection.version_id == version_id))
        write_build_index(db, version_id, sections, chunks, vectors, candidates)
        version.chunk_count = len(chunks)
        version.embedding_dimension = embedding.dimension
        version.embedding_model = embedding.model
        version.build_state = "succeeded"
        version.status = "ready"
        version.error_message = ""
        version.needs_ocr = needs_ocr
        version.parser_version = "v2"
        if document_scope == "personal":
            # If Wiki publication won the lock first, the newly ready version
            # invalidates its older binding before releasing this same lock.
            from app.db.models import PersonalWikiPage, PersonalWikiSource
            from app.wiki.service import touch
            db.flush()
            latest = db.scalar(select(DocumentVersion).where(DocumentVersion.document_id == document_id,
                DocumentVersion.status.in_(("ready", "published"))).order_by(DocumentVersion.version_no.desc()).limit(1))
            for page, source in db.execute(select(PersonalWikiPage, PersonalWikiSource).join(
                    PersonalWikiSource, PersonalWikiSource.wiki_page_id == PersonalWikiPage.id).where(
                    PersonalWikiSource.document_id == document_id, PersonalWikiSource.owner_id == document_owner,
                    PersonalWikiPage.owner_id == document_owner, PersonalWikiPage.deleted_at.is_(None))):
                if (source.version_id != latest.id or source.file_hash_snapshot != latest.file_hash
                        or source.parser_version_snapshot != latest.parser_version):
                    page.status = "stale"
                    touch(db, page)
        task.stage = "done"
        task.status = "succeeded"
        task.progress = 1.0
        task.lease_token = None
        task.lease_expires_at = None
        task.error_message = ""
        audit(db, version.uploaded_by, "document.built", "version", version_id)
        db.commit()
        return True
    except Exception as exc:
        db.rollback()
        if worker:
            exc.ingest_stage = stage
            exc.ingest_needs_ocr = needs_ocr
            raise
        message = f"[{stage}] {exc.code}: {exc.message}" if isinstance(exc, AppError) else f"[{stage}] BUILD_FAILED: {type(exc).__name__}"
        _fail(db, task_id, lease, message, needs_ocr=needs_ocr)
        if isinstance(exc, AppError):
            raise
        raise AppError("BUILD_FAILED", "文档解析失败，请检查文件格式后重试", 422) from exc


def _fail(db: Session, task_id: int, lease: str, message: str, *, status: str = "failed", needs_ocr: bool = False) -> bool:
    task = db.get(IngestionTask, task_id)
    if task is None:
        return False
    result = db.execute(update(IngestionTask).where(
        IngestionTask.id == task_id, IngestionTask.status == "running", IngestionTask.lease_token == lease,
    ).values(status=status, stage="queued" if status == "queued" else "failed", error_message=message[:400],
             lease_token=None, lease_expires_at=None, updated_at=clock.now().replace(tzinfo=None)))
    if result.rowcount != 1:
        db.rollback()
        return False
    db.execute(update(DocumentVersion).where(DocumentVersion.id == task.version_id,
        DocumentVersion.status.not_in(("deleted", "withdrawn", "published"))).values(
            status="processing" if status == "queued" else "failed", build_state="queued" if status == "queued" else "failed",
            error_message=message[:400], needs_ocr=needs_ocr))
    if status == "dead_letter":
        version = db.get(DocumentVersion, task.version_id)
        audit(db, version.uploaded_by if version else None, "document.dead_letter", "version", task.version_id)
    db.commit()
    return True


def retry_build(actor: Actor, db: Session, version_id: int) -> dict:
    version = require_campus_version(actor, db, version_id)
    task = db.scalar(
        select(IngestionTask).where(IngestionTask.version_id == version.id).order_by(IngestionTask.id.desc())
    )
    if task is None:
        raise not_found("构建任务不存在")
    return retry_task(actor, db, task)


@serialized_ingestion
def retry_task(actor: Actor, db: Session, task: IngestionTask, key: str | None = None) -> dict:
    from app.core.idempotency import replay, remember
    version = require_campus_version(actor, db, task.version_id)
    payload = {"task_id": task.id}
    target = f"task:{task.id}"
    cached = replay(db, key, actor.user_id, "admin.task.retry", payload, target=target)
    if cached:
        return cached
    if task.status in ("queued", "running"):
        raise conflict("任务正在构建中", "TASK_RUNNING")
    if task.status not in ("failed", "dead_letter") or version.status in ("published", "withdrawn", "deleted"):
        raise conflict("当前状态不可重试", "INVALID_STATE")
    active = db.scalar(select(IngestionTask.id).where(
        IngestionTask.version_id == version.id, IngestionTask.id != task.id,
        IngestionTask.status.in_(("queued", "running")),
    ).limit(1))
    if active is not None:
        raise conflict("该版本已有正在构建的任务", "TASK_RUNNING")
    audit(db, actor.user_id, "document.retry", "version", version.id,
          json.dumps({"status": task.status, "attempt": task.attempt, "error_message": task.error_message}, ensure_ascii=False))
    task.attempt, task.status, task.stage, task.progress, task.error_message = 0, "queued", "queued", 0.0, ""
    task.lease_token = task.lease_expires_at = None
    version.status, version.build_state, version.needs_ocr, version.error_message = "processing", "queued", False, ""
    db.commit()
    _dispatch(db, task.id, bool(settings.redis_url.strip()))
    db.refresh(version)
    result = version_view(version)
    remember(db, key, actor.user_id, "admin.task.retry", payload, result, target=target)
    db.commit()
    return result


def _require_publishable_pdf(db: Session, version: DocumentVersion) -> None:
    # Older ready versions may have been built before partial OCR was rejected.
    try:
        with storage.open_stream(version.file_path) as stream:
            digest = hashlib.sha256()
            while block := stream.read(64 * 1024):
                digest.update(block)
            stream.seek(max(0, stream.tell() - 1024))
            if digest.hexdigest() != version.file_hash or b"%%EOF" not in stream.read():
                raise conflict("PDF 原件不完整或已变化", "DOCUMENT_INCOMPLETE")
    except (OSError, ValueError, TypeError) as exc:
        raise conflict("PDF 原件无法核验", "DOCUMENT_INCOMPLETE") from exc
    page_count = _read_pdf_page_count(version)
    if not page_count or page_count > PDF_MAX_PAGES:
        raise conflict("PDF 页数无法核验或超过上限", "DOCUMENT_INCOMPLETE")
    pages = set()
    rows = db.execute(select(DocumentChunk.chunk_index, DocumentChunk.locator_json).where(
        DocumentChunk.version_id == version.id, func.trim(DocumentChunk.content) != "",
    ).order_by(DocumentChunk.chunk_index)).all()
    if len(rows) != version.chunk_count:
        raise conflict("PDF 分块不完整", "DOCUMENT_INCOMPLETE")
    for index, (actual_index, raw) in enumerate(rows):
        try:
            locator = json.loads(raw)
        except (TypeError, ValueError):
            locator = None
        page = locator.get("page") if isinstance(locator, dict) else None
        if index != actual_index or type(page) is not int:
            raise conflict("PDF 分块定位不完整", "DOCUMENT_INCOMPLETE")
        pages.add(page)
    if pages != set(range(1, page_count + 1)):
        raise conflict("PDF 存在缺页，不能发布", "DOCUMENT_INCOMPLETE")


def publish_version(
    actor: Actor, db: Session, version_id: int, replaces: list[int], expected_version: int | None = None
) -> dict:
    version = require_campus_version(actor, db, version_id)
    if version.status != "ready":
        raise conflict("只有待审核版本可以发布", "INVALID_STATE")
    if version.build_state != "succeeded" or version.chunk_count <= 0:
        raise conflict("构建未成功，不能发布", "BUILD_NOT_READY")
    if version.needs_ocr or version.error_message:
        raise conflict("资料未完整解析，不能发布", "DOCUMENT_INCOMPLETE")
    if version.file_type == "pdf":
        _require_publishable_pdf(db, version)
    if expected_version is not None and expected_version != version.version_no:
        raise conflict("版本状态已变化，请刷新后重新确认", "VERSION_CONFLICT")
    if version.effective_at and version.expires_at and version.effective_at > version.expires_at:
        raise invalid("生效日期不能晚于失效日期")

    replaced: list[int] = []
    for target_id in replaces:
        # 只能替代同一文档下的校园版本；个人/跨域 ID 与不存在 ID 同一 404。
        target = require_campus_version(actor, db, target_id)
        if target.document_id != version.document_id:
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
    version = require_campus_version(actor, db, version_id)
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
    _require_scope(scope)
    school = None
    if scope == "campus":
        school = db.get(School, effective_school_id(actor), populate_existing=True)
        if school is None or not school.has_campus_kb or not school.is_active:
            return {"scope": scope, "resolved_at": iso(clock.now()), "versions": [],
                    "usable_version_ids": [], "blocked": [], "requires_condition": False,
                    "has_restricted_versions": False, "school_kb_unavailable": True}
    today = clock.local_date()
    # 个人域的活跃版本 = 「已发布」或本人构建完成的 ready；校园域仍只认已发布。
    states = ("ready", "published") if scope == "personal" else ("published",)
    stmt = (
        select(DocumentVersion, Document)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(DocumentVersion.status.in_(states), Document.status == "active", Document.scope == scope)
    )
    if scope == "personal":
        stmt = stmt.where(Document.owner_id == actor.user_id)
    else:
        stmt = stmt.where(Document.school_id == effective_school_id(actor))
    rows = db.execute(stmt.order_by(Document.id, DocumentVersion.version_no.desc(), DocumentVersion.id.desc())
                      .execution_options(populate_existing=True)).all()

    usable: list[int] = []
    blocked: list[dict] = []
    versions: list[dict] = []
    requires_condition = False

    for version, document in rows:
        if document_ids and document.id not in document_ids:
            continue
        access_reason = knowledge_access_reason(actor, db, document, version, today=today, school=school)
        if access_reason not in (None, "source_not_applicable"):
            continue
        departments = _json_list(version.departments_json)
        grades = _json_list(version.grades_json)
        dept_ok = not departments or actor.department in departments
        applies = access_reason is None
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
                    "reason": ("department_mismatch" if not dept_ok else "grade_mismatch")
                              if departments or grades else "invalid_applicability",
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
    # The same user lock as privacy deletion makes the live check and click one
    # operation. Refresh after acquisition so a stale identity map cannot revive
    # an already deleted conversation. Transient missing-source projections are
    # retained for legacy callers and never create click records.
    initial = db.get(MessageCitation, citation_id)
    if initial is not None and initial.scope_snapshot == "campus":
        db_locks.enter_user_write_tx(db, actor.user_id)
        db.expire_all()
    citation = db.get(MessageCitation, citation_id)
    if citation is None:
        raise not_found("来源不存在")
    message = db.get(Message, citation.message_id)
    if message is None:
        raise not_found("来源不存在")
    conversation = db.get(Conversation, message.conversation_id)
    if (conversation is None or conversation.user_id != actor.user_id
            or conversation.deleted_at is not None or message.role != "assistant"):
        raise not_found("来源不存在")

    try:
        projection = citation_source_projection(actor, db, citation)
    except AppError as exc:
        if exc.code == "NOT_FOUND":
            raise not_found("来源不存在") from None
        raise
    if projection["reason"] in ("source_not_applicable", "source_school_unavailable"):
        raise not_found("来源不存在")
    version = db.get(DocumentVersion, citation.version_id)
    document = db.get(Document, version.document_id) if version else None
    if (conversation.scope == "campus" and document is not None and document.scope == "campus"
            and projection["accessible"]):
        # The source endpoint is the explicit drawer-open event. List projections
        # never call this function; database uniqueness handles repeat/racing opens.
        if db.get_bind().dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        db.execute(insert(CitationClickLog).values(citation_id=citation.id,
            answer_message_id=message.id, user_id=actor.user_id,
            clicked_at=clock.now().replace(tzinfo=None)).on_conflict_do_nothing(
                index_elements=["citation_id", "user_id"]))
        db.commit()
    return {
        "citation_id": citation.id,
        "citation_no": citation.citation_no,
        "title": citation.title_snapshot,
        "publisher": citation.publisher_snapshot,
        "version_no": citation.version_no_snapshot,
        "scope": citation.scope_snapshot,
        **projection,
        "locator_text": format_locator(projection["locator"], citation.title_snapshot) if projection["accessible"] else "",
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
    if kind == "table":
        prefix = f"第 {locator['page']} 页" if locator.get("page") else (locator.get("heading_path") or title)
        return " · ".join(p for p in (prefix, f"表格 #{locator.get('table_index', 0) + 1}") if p)
    if kind in {"paragraph", "section"}:
        heading = (locator.get("heading_path") or "").strip()
        if title and heading.startswith(title):
            heading = heading[len(title) :].strip(" /·")
        label = "章节" if kind == "section" else "段落"
        parts = [part for part in (heading, f"{label} #{locator.get('paragraph')}") if part]
        return " · ".join(parts) or "定位未提供"
    return "定位未提供"


def list_library(actor: Actor, db: Session, scope: str) -> list[dict]:
    _require_scope(scope)
    stmt = select(Document).where(Document.scope == scope, Document.status == "active")
    if scope == "personal":
        stmt = stmt.where(Document.owner_id == actor.user_id)
    else:
        school = db.get(School, effective_school_id(actor), populate_existing=True)
        if school is None or not school.has_campus_kb or not school.is_active:
            return []
        stmt = stmt.where(Document.school_id == effective_school_id(actor))
    documents = db.scalars(stmt.order_by(Document.created_at.desc(), Document.id.desc())
                           .execution_options(populate_existing=True)).all()
    result = []
    for document in documents:
        _, versions = _readable_versions(actor, db, document.id)
        if versions:
            result.append(document_view(db, document, versions=versions))
    return result


def delete_personal_document(actor: Actor, db: Session, document_id: int, key: str | None) -> dict:
    from app.core.idempotency import remember, replay

    payload = {"document_id": document_id}
    target = f"note:{document_id}"
    # 先做归属校验再回放幂等结果：未授权 ID 不能借旧结果泄露对象信息。
    document = require_owned_document(actor, db, document_id)
    cached = replay(db, key, actor.user_id, "personal.delete", payload, target=target)
    if cached:
        return cached

    versions = db.scalars(select(DocumentVersion).where(DocumentVersion.document_id == document.id)).all()
    version_ids = [version.id for version in versions]
    # This UPDATE locks the same task rows that the build replacement locks.
    db.execute(update(IngestionTask).where(IngestionTask.version_id.in_(version_ids)).values(
        status="canceled", lease_token=None, lease_expires_at=None, updated_at=clock.now().replace(tzinfo=None)))
    db.execute(select(DocumentVersion.id).where(DocumentVersion.id.in_(version_ids))
               .order_by(DocumentVersion.id).with_for_update()).all()
    db.execute(delete(DocumentCrossRef).where(DocumentCrossRef.from_version_id.in_(version_ids)))
    db.execute(delete(DocumentChunk).where(DocumentChunk.version_id.in_(version_ids)))
    db.execute(delete(DocumentSection).where(DocumentSection.version_id.in_(version_ids)))
    for version in versions:
        version.status = "deleted"
    from app.wiki.service import cascade_document_delete
    cascade_document_delete(db, actor.user_id, document.id)
    document.status = "deleted"
    audit(db, actor.user_id, "personal.deleted", "document", document.id)
    result = {"ok": True, "document_id": document.id, "deleted_versions": len(versions)}
    remember(db, key, actor.user_id, "personal.delete", payload, result, target=target)
    db.flush()
    return result


_PDF_PAGE_CACHE = OrderedDict()
_PDF_PAGE_CACHE_LOCK = threading.Lock()


def _read_pdf_page_count(version):
    """Read the physical /Pages tree, never infer page counts from text chunks."""
    key = (version.id, version.file_hash)
    with _PDF_PAGE_CACHE_LOCK:
        if key in _PDF_PAGE_CACHE:
            _PDF_PAGE_CACHE.move_to_end(key)
            return _PDF_PAGE_CACHE[key]
    count = None
    try:
        if version.file_type == "pdf" and version.file_path:
            with storage.open_stream(version.file_path) as stream:
                candidate = pdf_page_count(Path(stream.name))
            if type(candidate) is int and candidate > 0:
                count = candidate
    except Exception:
        count = None
    with _PDF_PAGE_CACHE_LOCK:
        # Concurrent misses may parse twice; unrelated cached versions never
        # wait for file I/O or pypdf. The existing entry wins on a raced fill.
        if key in _PDF_PAGE_CACHE:
            _PDF_PAGE_CACHE.move_to_end(key)
            return _PDF_PAGE_CACHE[key]
        _PDF_PAGE_CACHE[key] = count
        if len(_PDF_PAGE_CACHE) > 512:
            _PDF_PAGE_CACHE.popitem(last=False)
        return count


def pdf_metadata(version):
    exists = False
    try:
        exists = bool(version.file_type == "pdf" and version.file_path and storage.resolve(version.file_path).is_file())
    except (OSError, ValueError):
        pass
    count = _read_pdf_page_count(version) if exists else None
    return dict(parser_version=version.parser_version, has_pdf_file=exists, pdf_page_count=count,
                pdf_preview_allowed=bool(exists and count is not None and 1 <= count <= PDF_MAX_PAGES))


def require_pdf_file(actor, db, document_id, version_id=None):
    """Match reader version selection; campus additionally requires an active KB."""
    document, versions = _readable_versions(actor, db, document_id)
    if version_id is not None:
        selected = next((v for v in versions if v.id == version_id), None)
    else:
        selected = versions[0] if versions else None
    if selected is None or selected.file_type != "pdf" or not selected.file_path or not re.fullmatch(r"[0-9a-fA-F]{64}", selected.file_hash):
        raise not_found(_MISSING)
    try:
        path = storage.resolve(selected.file_path)
        if not path.is_file():
            raise FileNotFoundError()
    except (OSError, ValueError):
        raise not_found(_MISSING) from None
    return document, selected, path


def pdf_response(actor, db, document_id, version_id, request):
    from fastapi.responses import Response, StreamingResponse
    document, version, path = require_pdf_file(actor, db, document_id, version_id)
    try:
        stream = path.open("rb")
    except OSError:
        raise not_found(_MISSING) from None
    import os
    total = os.fstat(stream.fileno()).st_size
    etag = f'"v{version.id}-{version.file_hash}"'
    headers = {"Accept-Ranges": "bytes", "ETag": etag, "Content-Type": "application/pdf",
               "X-Content-Type-Options": "nosniff", "Content-Disposition": 'inline; filename="document.pdf"',
               "Content-Security-Policy": "default-src 'none'; sandbox", "X-Frame-Options": "DENY",
               "Referrer-Policy": "no-referrer", "Cache-Control": "private, " + (
                   "no-store" if document.scope == "personal" else "no-cache") + ", no-transform"}
    raw = request.headers.get("range")
    start, end, status = 0, total - 1, 200
    if total == 0:
        stream.close()
        headers.update({"Content-Range": "bytes */0", "Content-Length": "0"})
        return Response(status_code=416, headers=headers)
    if raw is not None and (request.headers.get("if-range") in (None, etag)):
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", raw)
        invalid = match is None or not total
        if not invalid:
            first, last = match.groups()
            invalid = not first and not last
            try:
                if first:
                    start, end = int(first), int(last) if last else total - 1
                else:
                    suffix = int(last)
                    invalid = invalid or suffix <= 0
                    start, end = max(0, total - suffix), total - 1
                invalid = invalid or start >= total or start > end
            except ValueError:
                invalid = True
        if invalid:
            stream.close()
            headers.update({"Content-Range": f"bytes */{total}", "Content-Length": "0"})
            return Response(status_code=416, headers=headers)
        end = min(end, total - 1)
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{total}"
    headers["Content-Length"] = str(max(0, end - start + 1))
    if request.method == "HEAD":
        stream.close()
        return Response(status_code=status, headers=headers)

    def chunks():
        try:
            stream.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                block = stream.read(min(65536, remaining))
                if not block:
                    break
                remaining -= len(block)
                yield block
        finally:
            stream.close()
    from starlette.background import BackgroundTask
    return StreamingResponse(chunks(), status_code=status, headers=headers, background=BackgroundTask(stream.close))


def cleanup_document_files(db, actor_id, versions, *, via="inline"):
    """Post-commit only. Each successful acknowledgement has its own audit."""
    from app.db.models import AuditLog
    failed = 0
    for version_id, file_path in versions:
        if not file_path:
            continue
        outcome = storage.delete(file_path)
        row = db.get(DocumentVersion, version_id, populate_existing=True)
        if row is None or row.status != "deleted" or row.file_path != file_path:
            continue
        row.updated_at = clock.now().replace(tzinfo=None)
        if outcome in ("deleted", "missing"):
            row.file_path = ""
            db.add(AuditLog(actor_id=actor_id, action="storage.cleanup_succeeded", target_type="document_version",
                           target_id=version_id, detail_json=json.dumps({"outcome": outcome, "via": via})))
        else:
            failed += 1
        db.commit()
    return failed


async def reap_deleted_document_files(ctx):
    from app.core.db import SessionLocal
    with SessionLocal() as db:
        rows = db.execute(select(DocumentVersion.id, DocumentVersion.file_path, Document.owner_id).join(
            Document, Document.id == DocumentVersion.document_id).where(DocumentVersion.status == "deleted",
            DocumentVersion.file_path != "").order_by(DocumentVersion.updated_at.asc(), DocumentVersion.id.asc()).limit(100)).all()
        db.rollback()
        failed = sum(cleanup_document_files(db, owner_id, [(version_id, path)], via="cron") for version_id, path, owner_id in rows)
    if failed:
        logging.getLogger(__name__).warning("deleted document file cleanup failures=%s", failed)
    return {"scanned": len(rows), "failed": failed}


def admin_overview(db: Session, *, school_id=None, owner_id=None) -> dict:
    today = clock.local_date()
    from app.db.models import Feedback, IngestionTask

    school_id = settings.school_id if school_id is None else school_id
    documents = db.scalar(select(func.count(Document.id)).where(Document.scope == "campus", Document.school_id == school_id)) or 0
    published = (
        db.scalar(
            select(func.count(DocumentVersion.id))
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.status == "published", Document.scope == "campus", Document.school_id == school_id)
        )
        or 0
    )
    ready = (
        db.scalar(
            select(func.count(DocumentVersion.id))
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.status == "ready", Document.scope == "campus", Document.school_id == school_id)
        )
        or 0
    )
    failed_tasks = (
        db.scalar(
            select(func.count(IngestionTask.id))
            .join(DocumentVersion, DocumentVersion.id == IngestionTask.version_id)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(IngestionTask.status.in_(("failed", "dead_letter")), Document.scope == "campus", Document.school_id == school_id)
        )
        or 0
    )
    pending_feedback = (
        db.scalar(
            select(func.count(Feedback.id))
            .join(Message, Message.id == Feedback.message_id)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(Feedback.status != "resolved", Conversation.scope == "campus", Conversation.user_id == owner_id, Conversation.deleted_at.is_(None))
        )
        or 0
    )
    conversations = (
        db.scalar(select(func.count(Conversation.id)).where(Conversation.scope == "campus", Conversation.user_id == owner_id, Conversation.deleted_at.is_(None))) or 0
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


GAP_TOPICS = (
    ("培养方案", ("第二课堂", "学分认定", "志愿服务", "社团", "竞赛")),
    ("奖助学金", ("奖学金", "助学金", "助学贷款", "资助", "困难生")),
    ("学籍管理", ("学籍", "休学", "复学", "转专业", "退学", "注册", "毕业", "学位")),
    ("毕业设计", ("查重", "论文", "答辩", "开题", "毕业设计")),
    ("教务制度", ("选课", "考试", "缓考", "重修", "成绩", "绩点", "学分上限", "辅修")),
    ("综合", ("图书", "借阅", "宿舍", "校园卡", "食堂", "水电", "校医院")),
)

_QUESTION_NOISE = re.compile(r"[\s，。！？、；：,.!?;:“”‘’（）()《》【】\[\]—\-]")


def _normalize_question(text: str) -> str:
    """只做标点与空白归一，避免把“怎么/如何”这类差异拆成两条缺口。"""
    return _QUESTION_NOISE.sub("", (text or "").lower())[:200]


def _gap_suggestion(question: str, reason_code: str) -> str:
    if reason_code == "MISSING_SCOPE_CONDITION":
        return "为已发布版本补全适用年级/院系"
    for category, keywords in GAP_TOPICS:
        if any(keyword in question for keyword in keywords):
            return f"建议补充「{category}」类资料"
    if reason_code == "NO_PUBLISHED_SOURCE":
        return "该主题尚无已发布资料，建议上传并发布"
    return "现有资料未覆盖，建议补充对应条款"


def knowledge_gaps(db: Session, limit: int = 50, days: int | None = None,
                   school_id: int | None = None) -> dict:
    """Keep existing callers on the scoped, redacted v2 aggregation."""
    from app.admin.rag_metrics import knowledge_gaps as aggregate_gaps

    return aggregate_gaps(db, limit=limit, days=days, school_id=school_id)
