"""Read-only source projections and availability."""
from __future__ import annotations

from app.auth.service import effective_school_id
from app.core.clock import clock, iso
from app.core.errors import invalid, not_found
from app.db.models import AcademicImportBatch, Document, DocumentVersion

SOURCE_KINDS = ("knowledge_version", "academic_batch")
BLOCK_REASONS = (
    "source_deleted",
    "source_withdrawn",
    "source_expired",
    "source_not_effective",
    "source_unlinked",
)


def build_source_ref(actor, db, source_kind: str, source_id: int) -> dict:
    if source_kind not in SOURCE_KINDS:
        raise invalid("未知的来源类型")
    block_reason = None
    if source_kind == "knowledge_version":
        version = db.get(DocumentVersion, source_id)
        document = db.get(Document, version.document_id) if version is not None else None
        if (
            version is None
            or document is None
            or document.scope not in ("campus", "personal")
            or (document.scope == "personal" and document.owner_id != actor.user_id)
            or (document.scope == "campus" and actor.role != "admin" and document.school_id is not None
                and document.school_id != effective_school_id(actor))
        ):
            raise not_found()
        today = clock.local_date()
        if document.status != "active":
            block_reason = "source_deleted"
        elif version.status == "withdrawn":
            block_reason = "source_withdrawn"
        elif version.expires_at is not None and version.expires_at < today:
            block_reason = "source_expired"
        elif version.effective_at is not None and version.effective_at > today:
            block_reason = "source_not_effective"
        elif document.scope == "campus" and version.status != "published":
            block_reason = "source_not_effective"
        elif document.scope == "personal" and version.status not in ("ready", "published"):
            block_reason = "source_not_effective"
        return {
            "source_kind": source_kind,
            "source_id": version.id,
            "label": f"{document.title} v{version.version_no}",
            "scope": document.scope,
            "publisher": version.publisher or None,
            "source_url": version.source_url or None,
            "file_name": version.file_name or None,
            "file_sha256": version.file_hash or None,
            "captured_at": iso(version.created_at),
            "effective_at": version.effective_at.isoformat() if version.effective_at is not None else None,
            "expires_at": version.expires_at.isoformat() if version.expires_at is not None else None,
            "usable": block_reason is None,
            "availability_status": "usable" if block_reason is None else "blocked_by_source",
            "block_reason": block_reason,
        }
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
