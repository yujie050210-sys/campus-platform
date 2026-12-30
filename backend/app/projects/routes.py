"""Private project metadata and source selection endpoints."""
from typing import Annotated

from fastapi import Request, APIRouter, Depends, Header, Query
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_student
from app.core.db import get_db
from app.projects import candidates, service
from app.projects.schemas import ProjectCreate, ProjectPatch, SourceReplacement

router = APIRouter(prefix="/projects", tags=["projects"])
Owner = Annotated[Actor, Depends(require_student)]
Database = Annotated[Session, Depends(get_db)]
IdempotencyKey = Annotated[str | None, Header(alias="X-Idempotency-Key", min_length=1, max_length=80)]


@router.get("")
def list_projects(actor: Owner, db: Database):
    return service.list_projects(actor, db)


@router.post("")
def create_project(payload: ProjectCreate, actor: Owner, db: Database, key: IdempotencyKey = None):
    return service.create_project(actor, db, payload, key)


@router.get("/{project_id}")
def get_project(project_id: int, actor: Owner, db: Database):
    return service.project_view(service.owned_project(db, actor, project_id))


@router.patch("/{project_id}")
def patch_project(project_id: int, payload: ProjectPatch, actor: Owner, db: Database, key: IdempotencyKey = None):
    return service.patch_project(actor, db, project_id, payload, key)


@router.get("/{project_id}/sources")
def get_sources(project_id: int, actor: Owner, db: Database):
    return service.get_sources(actor, db, project_id)


@router.put("/{project_id}/sources")
def replace_sources(project_id: int, payload: SourceReplacement, actor: Owner, db: Database, key: IdempotencyKey = None):
    return service.replace_sources(actor, db, project_id, payload, key)


@router.get("/{project_id}/context-options")
def context_options(
    project_id: int, actor: Owner, db: Database,
    q: str | None = Query(default=None, max_length=160),
    kinds: list[str] | None = Query(default=None, max_length=3),
    cursor: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=25, ge=1, le=100),
):
    service.owned_project(db, actor, project_id)
    return candidates.context_options(actor, db, project_id, q=q, kinds=kinds, cursor=cursor, limit=limit)


def optional_project(request: Request) -> int | None:
    from app.core.errors import invalid
    values = request.query_params.getlist("project_id")
    if not values:
        return None
    value = values[0]
    if len(values) != 1 or not value.isascii() or not value.isdecimal() or len(value) > 19 or int(value) < 1:
        raise invalid("项目参数无效")
    return int(value)
