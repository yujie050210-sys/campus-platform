"""Personal Wiki endpoints share the local owner's authorization."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Response
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from typing import Literal
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_actor
from app.core.config import settings
from app.core.db import get_db
from app.core.db_locks import enter_user_write_tx
from app.core.errors import not_found
from app.db.models import PersonalWikiPage, WikiCompileTask
from app.wiki import service as s
from app.wiki.compiler_worker import compile_personal_wiki, enqueue

router = APIRouter(prefix="/personal-wiki", tags=["personal-wiki"])


def student(actor):
    from app.auth.service import require_owner
    return require_owner(actor)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Create(Input):
    slug: str | None = Field(default=None, min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=160)
    category: str = Field(default="课程笔记", max_length=64)
    body_md: str = Field(default="", max_length=65536)
    backlinks_json: str | list[str] = "[]"
    client_uuid: str | None = Field(default=None, max_length=36, min_length=1)


class Patch(Input):
    expected_version: int = Field(ge=1)
    slug: str | None = Field(default=None, min_length=1, max_length=120)
    title: str | None = Field(default=None, min_length=1, max_length=160)
    category: str | None = Field(default=None, max_length=64)
    body_md: str | None = Field(default=None, max_length=65536)
    backlinks_json: str | list[str] | None = None


class Resolve(Input):
    expected_version: int = Field(ge=1)
    decision: str = Field(validation_alias=AliasChoices("decision", "resolution"))
    append_mine: bool = False


class Compile(Input):
    document_ids: list[int] = Field(min_length=1, max_length=20)
    wiki_id: int | None = Field(default=None, gt=0, validation_alias=AliasChoices("wiki_id", "target_wiki_id"))
    mode: Literal["rebuild", "incremental"] = "incremental"
    slug: str | None = Field(default=None, min_length=1, max_length=120)
    title: str | None = Field(default=None, min_length=1, max_length=160)
    category: str = Field(default="课程笔记", max_length=64)


class Plan(Input):
    exam_date: str
    daily_minutes: int = Field(ge=10, le=480)
    title: str | None = Field(default=None, min_length=1, max_length=120)


@router.get("")
def pages(q: str = "", status: str | None = None, document_id: int | None = None,
          actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    student(actor)
    stmt = select(PersonalWikiPage).where(PersonalWikiPage.owner_id == actor.user_id, PersonalWikiPage.deleted_at.is_(None))
    if q:
        stmt = stmt.where(PersonalWikiPage.title.contains(q[:160], autoescape=True))
    if status:
        stmt = stmt.where(PersonalWikiPage.status == status)
    if document_id is not None:
        from app.db.models import PersonalWikiSource
        stmt = stmt.where(PersonalWikiPage.id.in_(select(PersonalWikiSource.wiki_page_id).where(
            PersonalWikiSource.owner_id == actor.user_id, PersonalWikiSource.document_id == document_id)))
    return {"items": [s.page_view(db, row) for row in db.scalars(stmt.order_by(PersonalWikiPage.id))]}


@router.post("")
def create(payload: Create, actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    student(actor)
    enter_user_write_tx(db, actor.user_id)
    try:
        raw = payload.model_dump(exclude={"client_uuid"}, exclude_none=True)
        raw.setdefault("slug", "note-" + (payload.client_uuid or s.uuid7()))
        row = s.create_page(db, actor.user_id, raw, payload.client_uuid)
        result = s.page_view(db, row)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


@router.post("/compile")
async def compile_wiki(payload: Compile, response: Response, actor: Actor = Depends(require_actor),
                       db: Session = Depends(get_db),
                       key: str | None = Header(default=None, alias="X-Idempotency-Key")):
    student(actor)
    if key is not None and not 1 <= len(key) <= 128:
        s.fail("INVALID_IDEMPOTENCY_KEY")
    enter_user_write_tx(db, actor.user_id)
    try:
        raw = payload.model_dump(exclude_none=True)
        s.validate_fields({k: v for k, v in raw.items() if k in s.FIELDS})
        row = s.new_compile_task(db, actor.user_id, raw, key or s.uuid7())
        task_id = row.id
        db.commit()
    except Exception:
        db.rollback()
        raise
    use_async = bool(settings.redis_url.strip())
    response.status_code = 202 if use_async else 200
    if use_async:
        await enqueue(task_id)
    else:
        await compile_personal_wiki({}, task_id, synchronous=True)
    db.expire_all()
    task = db.get(WikiCompileTask, task_id)
    result = {"task": s.task_view(task)}
    if task.status == "succeeded":
        summary = s.task_view(task)["result_summary"]
        result["pages"] = [s.page_view(db, s.owned(db, actor.user_id, ident))
                           for ident in summary.get("published_pages", []) + summary.get("pending_candidates", [])]
    return result


@router.get("/compile-tasks/{task_id}")
def compile_task(task_id: int, actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    student(actor)
    row = db.get(WikiCompileTask, task_id)
    if row is None or row.owner_id != actor.user_id:
        raise not_found()
    return s.task_view(row)


@router.get("/{wiki_id}")
def page(wiki_id: int, actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    student(actor)
    return s.page_view(db, s.owned(db, actor.user_id, wiki_id))


@router.patch("/{wiki_id}")
def patch(wiki_id: int, payload: Patch, actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    student(actor)
    enter_user_write_tx(db, actor.user_id)
    try:
        row = s.owned(db, actor.user_id, wiki_id)
        s.patch_page(db, row, payload.model_dump(exclude_unset=True, exclude={"expected_version"}), payload.expected_version)
        result = s.page_view(db, row)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


@router.delete("/{wiki_id}")
def delete_page(wiki_id: int, expected_version: int | None = None, actor: Actor = Depends(require_actor),
                db: Session = Depends(get_db)):
    student(actor)
    enter_user_write_tx(db, actor.user_id)
    try:
        row = s.owned(db, actor.user_id, wiki_id)
        if expected_version is not None and row.version != expected_version:
            s.fail("VERSION_CONFLICT", 409)
        s.delete_page(db, row)
        db.commit()
        return {"ok": True}
    except Exception:
        db.rollback()
        raise


@router.post("/{wiki_id}/resolve-candidate")
def resolve(wiki_id: int, payload: Resolve, actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    student(actor)
    enter_user_write_tx(db, actor.user_id)
    try:
        row = s.owned(db, actor.user_id, wiki_id)
        try:
            s.resolve_candidate(db, row, payload.expected_version, payload.decision, payload.append_mine)
        except s.AppError as exc:
            if exc.code == "SOURCE_UNAVAILABLE":
                s.touch(db, row)
                db.commit()  # Persist invalid-candidate erasure before returning 409.
            raise
        result = s.page_view(db, row)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


@router.post("/{wiki_id}/plan-preview")
def plan_preview(wiki_id: int, payload: Plan, actor: Actor = Depends(require_actor), db: Session = Depends(get_db),
                  key: str | None = Header(default=None, alias="X-Idempotency-Key")):
    from app.agent.runtime import draft_wiki_review_plan
    student(actor)
    enter_user_write_tx(db, actor.user_id)
    try:
        result = draft_wiki_review_plan(actor, db, wiki_id, payload.model_dump(mode="json"), key)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
