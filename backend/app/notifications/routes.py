"""Authenticated notification API; filtering/materialization lives in the service."""
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_actor
from app.core.db import get_db
from app.notifications import service

router = APIRouter(prefix="/notifications", tags=["notifications"])
Kind = Literal["ddl_due", "class_soon", "campus_doc", "system"]


class ReadAllBody(BaseModel):
    kind: Kind | None = None


def _materialize(actor: Actor, db: Session):
    if service.materialize(actor, db):
        db.commit()


@router.get("")
def list_notifications(cursor: int | None = Query(None, ge=1), limit: int = Query(20, ge=1),
                       kind: Kind | None = None, unread_only: bool = False,
                       actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    _materialize(actor, db)
    return service.list_notifications(actor, db, cursor, limit, kind, unread_only)


@router.get("/unread-count")
def unread_count(actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    _materialize(actor, db)
    return service.unread_counts(actor, db)


@router.post("/read-all")
def read_all(payload: ReadAllBody | None = None, actor: Actor = Depends(require_actor),
             db: Session = Depends(get_db)):
    return service.mark_all_read(actor, db, payload.kind if payload else None)


@router.post("/{notification_id}/read")
def read(notification_id: int, actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    return service.mark_read(actor, db, notification_id)
