"""ARQ ingestion with DB leases. Importing this module never opens the DB."""
from datetime import timedelta
import secrets

LEASE_TTL_SECONDS = 360
MAX_ATTEMPTS = 3


def claim_task(db, task_id: int) -> str | None:
    from sqlalchemy import update, or_, and_
    from app.core.clock import clock
    from app.db.models import IngestionTask

    now = clock.now().replace(tzinfo=None)
    token = secrets.token_hex(16)
    result = db.execute(update(IngestionTask).where(
        IngestionTask.id == task_id,
        or_(IngestionTask.status == "queued", and_(IngestionTask.status == "running", IngestionTask.lease_expires_at < now)),
    ).values(status="running", stage="parse", progress=.25, attempt=IngestionTask.attempt + 1,
             lease_token=token, lease_expires_at=now + timedelta(seconds=LEASE_TTL_SECONDS), updated_at=now))
    db.commit()
    return token if result.rowcount == 1 else None


async def ingest_document_version(ctx: dict, task_id: int) -> dict:
    from arq import Retry
    from app.core.db import SessionLocal
    from app.core.errors import AppError
    from app.db.models import IngestionTask
    from app.knowledge import service

    with SessionLocal() as db:
        token = claim_task(db, task_id)
        if token is None:
            return {"task_id": task_id, "status": "skipped"}
        task = db.get(IngestionTask, task_id)
        version_id, attempt = task.version_id, task.attempt
        try:
            built = service._build(version_id, task_id, db, lease=token, worker=True)
            return {"task_id": task_id, "status": "succeeded" if built else "canceled"}
        except Exception as exc:
            db.rollback()
            permanent = isinstance(exc, FileNotFoundError) or isinstance(exc, AppError) and exc.code in (
                "OCR_REQUIRED", "EMPTY_DOCUMENT", "UNSUPPORTED_TYPE", "INVALID_VERSION_STATE",
                "DOCUMENT_INCOMPLETE", "PDF_PAGE_LIMIT_EXCEEDED", "DOCX_ZIP_BUDGET_EXCEEDED",
                "DOCUMENT_TEXT_BUDGET_EXCEEDED", "DOCUMENT_PARSE_TIMEOUT", "DOCUMENT_PARSE_FAILED")
            code = exc.code if isinstance(exc, AppError) else type(exc).__name__
            stage = getattr(exc, "ingest_stage", "parse")
            status = "dead_letter" if permanent or attempt >= MAX_ATTEMPTS else "queued"
            summary = f"[{stage}] {code}" + (": RETRY_LIMIT" if not permanent and attempt >= MAX_ATTEMPTS else "")
            changed = service._fail(db, task_id, token, summary, status=status,
                                    needs_ocr=getattr(exc, "ingest_needs_ocr", False))
            if not changed:
                return {"task_id": task_id, "status": "canceled"}
            if status == "queued":
                raise Retry(defer=ctx.get("retry_base_seconds", 5.0) * 2 ** (attempt - 1)) from exc
            return {"task_id": task_id, "status": "dead_letter"}
