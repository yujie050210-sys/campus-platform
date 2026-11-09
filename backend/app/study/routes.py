"""学习模块 HTTP 接口。"""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_student
from app.core.clock import clock
from app.core.db import get_db
from app.db.models import DailyCheckin, StudyPlan
from app.study import checkins, focus, service, summary

router = APIRouter(tags=["study"])


class PlanTaskInput(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    scheduled_date: str | None = None
    estimated_minutes: int = 25
    priority: str = "normal"


class PlanInput(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    goal: str = ""
    start_date: str | None = None
    end_date: str | None = None
    daily_minutes: int = 60
    tasks: list[PlanTaskInput] = []


class PlanPatch(BaseModel):
    title: str | None = None
    goal: str | None = None
    status: str | None = None
    expected_version: int | None = None


class TaskInput(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    plan_id: int | None = None
    scheduled_date: str | None = None
    estimated_minutes: int = 25
    priority: str = "normal"


class TaskPatch(BaseModel):
    title: str | None = None
    scheduled_date: str | None = None
    estimated_minutes: int | None = None
    priority: str | None = None
    status: str | None = None
    expected_version: int | None = None


class FocusInput(BaseModel):
    duration_minutes: int = 25
    task_id: int | None = None


class FocusTransition(BaseModel):
    action: str
    expected_version: int | None = None


class CheckinInput(BaseModel):
    note: str = ""
    share_note: bool = False


@router.get("/today")
def today(
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    local = clock.local_date()
    plans = db.scalars(
        select(StudyPlan).where(StudyPlan.owner_id == actor.user_id, StudyPlan.status == "active")
    ).all()
    return {
        "date": local.isoformat(),
        "weekday": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][local.weekday()],
        "tasks": service.list_tasks(actor, db, local_date=local),
        "unplanned": service.unplanned_tasks(actor, db),
        "plans": [service.plan_view(db, p) for p in plans],
        "focus": focus.current_focus(actor, db),
        "checkin": checkins.today_checkin(actor, db),
        "summary": summary.today_summary(actor, db),
    }


@router.get("/plans")
def get_plans(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return {"items": service.list_plans(actor, db)}


@router.post("/plans")
def post_plan(
    payload: PlanInput,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    return service.create_plan(actor, db, payload.model_dump(), idempotency_key)


@router.get("/plans/{plan_id}")
def get_plan(plan_id: int, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.get_plan(actor, db, plan_id)


@router.patch("/plans/{plan_id}")
def patch_plan(plan_id: int, payload: PlanPatch, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.update_plan(actor, db, plan_id, payload.model_dump(exclude_unset=True))


@router.get("/tasks")
def get_tasks(
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    local_date: str | None = Query(default=None, alias="date"),
    include_archived: bool = False,
):
    day = date.fromisoformat(local_date) if local_date else None
    return {"items": service.list_tasks(actor, db, local_date=day, include_archived=include_archived)}


@router.post("/tasks")
def post_task(
    payload: TaskInput,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    return service.create_task(actor, db, payload.model_dump(), idempotency_key)


@router.patch("/tasks/{task_id}")
def patch_task(
    task_id: int,
    payload: TaskPatch,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    return service.update_task(actor, db, task_id, payload.model_dump(exclude_unset=True), idempotency_key)


@router.post("/tasks/{task_id}/complete")
def post_complete(task_id: int, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.complete_task(actor, db, task_id)


@router.post("/tasks/{task_id}/reopen")
def post_reopen(task_id: int, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.reopen_task(actor, db, task_id)


@router.post("/tasks/{task_id}/archive")
def post_archive(task_id: int, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.archive_task(actor, db, task_id)


@router.post("/focus/sessions")
def start_focus(
    payload: FocusInput,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    return focus.start_focus(actor, db, payload.duration_minutes, payload.task_id, idempotency_key)


@router.get("/focus/sessions/current")
def get_current_focus(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return {"session": focus.current_focus(actor, db)}


@router.get("/focus/sessions")
def get_sessions(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return {"items": focus.list_sessions(actor, db)}


@router.post("/focus/sessions/{session_id}/transition")
def post_transition(
    session_id: int,
    payload: FocusTransition,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    return focus.transition(actor, db, session_id, payload.action, payload.expected_version)


@router.get("/checkins/today")
def get_checkin(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return {"checkin": checkins.today_checkin(actor, db), "streak": checkins.get_streak(actor, db)}


@router.post("/checkins")
def post_checkin(
    payload: CheckinInput,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    return checkins.check_in(actor, db, payload.note, payload.share_note, idempotency_key)


@router.get("/study/summary")
def get_summary(
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    start: str | None = None,
    end: str | None = None,
):
    today = clock.local_date()
    start_date = date.fromisoformat(start) if start else today.replace(day=1)
    end_date = date.fromisoformat(end) if end else today
    return summary.study_summary(actor, db, start_date, end_date)


@router.get("/study/recent-sessions")
def get_recent_sessions(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return {"items": summary.recent_sessions(actor, db)}


@router.get("/study/notes")
def get_notes(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(DailyCheckin)
        .where(DailyCheckin.user_id == actor.user_id)
        .order_by(DailyCheckin.local_date.desc())
        .limit(14)
    ).all()
    return {"items": [checkins.checkin_view(r) for r in rows]}
