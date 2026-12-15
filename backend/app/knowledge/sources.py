"""Read-only source projections and availability."""
from __future__ import annotations

import json
from datetime import date

from app.auth.service import effective_school_id
from app.core.clock import clock, iso
from app.core.errors import AppError, invalid, not_found
from app.db.models import AcademicImportBatch, Document, DocumentChunk, DocumentVersion, School

SOURCE_KINDS = ("knowledge_version", "academic_batch")
BLOCK_REASONS = (
    "source_deleted",
    "source_withdrawn",
    "source_expired",
    "source_not_effective",
    "source_not_applicable",
    "source_school_unavailable",
    "source_unlinked",
)


def is_effective(version: DocumentVersion, today: date) -> bool:
    return not ((version.effective_at and version.effective_at > today)
                or (version.expires_at and version.expires_at < today))


def _conditions(raw: str) -> list[str] | None:
    """Malformed restrictions must never turn into unrestricted access."""
    try:
        values = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return None
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        return None
    return values


def version_applies(actor, version: DocumentVersion) -> bool:
    departments = _conditions(version.departments_json)
    grades = _conditions(version.grades_json)
    return (departments is not None and grades is not None
            and (not departments or actor.department in departments)
            and (not grades or actor.grade in grades))


def require_knowledge_boundary(actor, document: Document) -> None:
    """No role bypass: governance and ordinary reads share tenant ownership."""
    if (document.scope not in ("campus", "personal")
            or (document.scope == "personal" and document.owner_id != actor.user_id)
            or (document.scope == "campus" and document.school_id != effective_school_id(actor))):
        raise not_found()


def knowledge_access_reason(actor, db, document: Document | None,
                            version: DocumentVersion | None, *, today: date | None = None,
                            school: School | None = None) -> str | None:
    """Common ordinary-read authorization; foreign objects are indistinguishable 404s.

    A same-owner/school historical source can expose safe metadata plus a reason.
    Content readers require the returned reason to be None before loading chunks
    or opening files. Governance preview deliberately has its own status policy.
    """
    if document is not None:
        require_knowledge_boundary(actor, document)
    if document is None or version is None or version.document_id != document.id:
        return "source_deleted"
    if document.status != "active":
        return "source_deleted"
    if version.status == "withdrawn":
        return "source_withdrawn"
    today = today or clock.local_date()
    if not is_effective(version, today):
        return "source_expired" if version.expires_at and version.expires_at < today else "source_not_effective"
    allowed = ("ready", "published") if document.scope == "personal" else ("published",)
    if version.status not in allowed or version.needs_ocr:
        return "source_not_effective"
    if not version_applies(actor, version):
        return "source_not_applicable"
    if document.scope == "campus":
        if school is None or school.id != document.school_id:
            school = db.get(School, effective_school_id(actor), populate_existing=True)
        if school is None or not school.is_active or not school.has_campus_kb:
            return "source_school_unavailable"
    return None


def _knowledge_source_ref(document, version, block_reason) -> dict:
    usable = block_reason is None
    return {
        "source_kind": "knowledge_version",
        "source_id": version.id if usable else None,
        "label": f"{document.title} v{version.version_no}",
        "scope": document.scope,
        "publisher": version.publisher or None,
        "source_url": (version.source_url or None) if usable else None,
        "file_name": (version.file_name or None) if usable else None,
        "file_sha256": (version.file_hash or None) if usable else None,
        "captured_at": iso(version.created_at),
        "effective_at": version.effective_at.isoformat() if version.effective_at is not None else None,
        "expires_at": version.expires_at.isoformat() if version.expires_at is not None else None,
        "usable": usable,
        "availability_status": "usable" if usable else "blocked_by_source",
        "block_reason": block_reason,
    }


def historical_source(actor, db, version_id: int, *, scope: str | None):
    """Keep foreign document metadata out of the owner's conversation history."""
    version = db.get(DocumentVersion, version_id, populate_existing=True)
    document = db.get(Document, version.document_id, populate_existing=True) if version is not None else None
    try:
        reason = knowledge_access_reason(actor, db, document, version)
    except AppError as exc:
        if exc.code != "NOT_FOUND":
            raise
        document = None
        reason = "source_school_unavailable" if scope == "campus" else "source_not_applicable"
    return version, document, reason


def citation_source_projection(actor, db, citation) -> dict:
    """Revalidate every historical citation without reviving snapshot content."""
    version, document, reason = historical_source(actor, db, citation.version_id, scope=citation.scope_snapshot)
    chunk = db.get(DocumentChunk, citation.chunk_id, populate_existing=True) if reason is None else None
    if reason is None and (chunk is None or chunk.version_id != version.id):
        reason = "source_deleted"
    usable = reason is None
    if version is not None and document is not None:
        source_ref = _knowledge_source_ref(document, version, reason)
    else:
        source_ref = {**unlinked_source_ref(), "source_kind": "knowledge_version", "source_id": None,
                      "label": f"{citation.title_snapshot} v{citation.version_no_snapshot}",
                      "scope": citation.scope_snapshot, "publisher": citation.publisher_snapshot or None,
                      "block_reason": reason}
    try:
        locator = json.loads(citation.locator_snapshot or "{}") if usable else {}
    except (TypeError, ValueError):
        locator = {}
    if not isinstance(locator, dict):
        locator = {}
    return {
        "accessible": usable,
        "usable": usable,
        "state": "available" if usable else (reason or "source_unlinked").removeprefix("source_"),
        "reason": reason,
        "source_ref": source_ref,
        "quote": citation.quote_snapshot if usable else "",
        "locator": locator,
        "source_url": source_ref["source_url"],
        "source_id": version.id if usable else None,
        "document_id": document.id if usable else None,
        "version_id": version.id if usable else None,
        "published_at": version.published_at.isoformat() if version and version.published_at else None,
        "effective_at": version.effective_at.isoformat() if version and version.effective_at else None,
    }


def build_source_ref(actor, db, source_kind: str, source_id: int) -> dict:
    if source_kind not in SOURCE_KINDS:
        raise invalid("未知的来源类型")
    if source_kind == "knowledge_version":
        version = db.get(DocumentVersion, source_id, populate_existing=True)
        document = db.get(Document, version.document_id, populate_existing=True) if version is not None else None
        if version is None or document is None:
            raise not_found()
        block_reason = knowledge_access_reason(actor, db, document, version)
        return _knowledge_source_ref(document, version, block_reason)
    batch = db.get(AcademicImportBatch, source_id)
    if batch is None or batch.user_id != actor.user_id:
        raise not_found()
    usable = batch.status == "committed" or (
        batch.status == "superseded" and batch.result_revision is not None
    )
    return {
        "source_kind": source_kind,
        "source_id": batch.id,
        "label": f"学业导入·{batch.kind}·{batch.term}",
        "scope": "personal",
        "publisher": None,
        "source_url": None,
        "file_name": batch.source_file_name,
        "file_sha256": batch.source_file_sha256,
        "captured_at": iso(batch.created_at),
        "effective_at": None,
        "expires_at": None,
        "usable": usable,
        "availability_status": "usable" if usable else "blocked_by_source",
        "block_reason": None if usable else "source_not_effective",
    }


def unlinked_source_ref() -> dict:
    return {
        "source_kind": "academic_batch",
        "source_id": 0,
        "label": "无来源",
        "scope": "personal",
        "publisher": None,
        "source_url": None,
        "file_name": None,
        "file_sha256": None,
        "captured_at": None,
        "effective_at": None,
        "expires_at": None,
        "usable": False,
        "availability_status": "blocked_by_source",
        "block_reason": "source_unlinked",
    }
