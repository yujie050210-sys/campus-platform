"""学习模块 HTTP 接口。

B03-02：写路由统一拥有事务（try/commit/except rollback），service 写函数只 flush；
只读端点默认不 commit。唯一例外是读取路径触发失联结算：路由仅在本次确实发生
结算时提交，普通读取与 40 分钟正常 auto-finish 仍只 flush、不提交。
complete/reopen/archive 新增必填 expected_version（缺失/非整数由 service 统一
返回 400），PATCH 的 expected_version 同样必填。B05-01：DELETE /plans/{id}
同样必填 expected_version（body），GET /tasks 支持 start/end 闭区间。
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_student
from app.core.clock import clock
from app.core.db import get_db
from app.core.errors import AppError
from app.db.models import DailyCheckin, StudyPlan
from app.study import checkins, focus, service, summary

router = APIRouter(tags=["study"])


class PlanTaskInput(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    scheduled_date: str | None = None
    estimated_minutes: int = 25
    priority: str = "normal"
    planned_start_time: Any = None
    kind: str = "task"
    due_at: Any = None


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
    # 宽松类型 + service 手动校验：缺失/非整数统一 400（而非 pydantic 422）。
    expected_version: Any = None


class TaskInput(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    plan_id: int | None = None
    scheduled_date: str | None = None
    # 宽松类型 + service 严格解析：非法值统一 400 VALIDATION_ERROR（而非 pydantic 422）。
    planned_start_time: Any = None
    estimated_minutes: int = 25
    priority: str = "normal"
    kind: str = "task"
    due_at: Any = None


class TaskPatch(BaseModel):
    title: str | None = None
    scheduled_date: str | None = None
    # 宽松类型 + exclude_unset：未传字段保持原值，传 null 才清空。
    planned_start_time: Any = None
    estimated_minutes: int | None = None
    priority: str | None = None
    status: str | None = None
    expected_version: Any = None
    kind: str | None = None
    due_at: Any = None


class PlanDeleteInput(BaseModel):
    """DELETE /plans/{id} 的版本 body；可选以便缺失时由 service 返回 400 VERSION_REQUIRED。"""

    expected_version: Any = None


class TaskVersionInput(BaseModel):
    """complete/reopen/archive 的版本 body；可选以便缺失时由 service 返回 400。"""

    expected_version: Any = None


class FocusInput(BaseModel):
    duration_minutes: Any = 25
    task_id: int | None = None


class ManualFocusInput(BaseModel):
    ended_at: Any = None
    duration_minutes: Any = None
    task_id: int | None = None


class FocusTransition(BaseModel):
    action: str
    # 宽松类型 + service 手动校验：缺失/非整数统一 400（而非 pydantic 422）。
    # B04 D2：pause/resume/finish 三动作都必填，不再接受可选盲写。
    expected_version: Any = None


class CheckinInput(BaseModel):
    note: str = ""
    share_note: bool = False


def _focus_session_for_client(view: dict | None) -> dict | None:
    """失联结算后的视图是 ended 状态；/today 和 current 仍只把进行中会话给前端。"""
    if view and view.get("status") in {"running", "paused"}:
        return view
    return None


def _stale_settled(views: list[dict | None]) -> bool:
    """三条读取路径共用的判定：本次是否真的发生了失联结算。"""
    return any(bool(view and view.get("stale_truncated")) for view in views)


_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _query_date(value: str | None) -> date | None:
    """查询参数日期：仅接受 YYYY-MM-DD；未提供返回 None，其余统一 400。

    先做词法门禁再解析：Python 3.11+ 的 date.fromisoformat 还接受紧凑日期
    （20260601）和 ISO 周日期（2026-W23-1），都超出冻结接口的 YYYY-MM-DD 约定。
    """
    if value is None:
        return None
    if _DATE_RE.fullmatch(value) is None:
        raise AppError("VALIDATION_ERROR", "日期格式应为 YYYY-MM-DD", 400)
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise AppError("VALIDATION_ERROR", "日期格式应为 YYYY-MM-DD", 400) from exc


def _commit_if_stale(db: Session, views: list[dict | None]) -> bool:
    """只有本次读取真的结算了失联会话才提交；普通读取/ auto-finish 不提交。"""
    if not _stale_settled(views):
        return False
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    return True


@router.get("/today")
def today(
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    local = clock.local_date()
    plans = db.scalars(
        select(StudyPlan).where(StudyPlan.owner_id == actor.user_id, StudyPlan.deleted_at.is_(None), StudyPlan.status == "active")
    ).all()
    focus_view = focus.current_focus(actor, db)
    payload = {
        "date": local.isoformat(),
        "weekday": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][local.weekday()],
        "tasks": service.list_tasks(actor, db, local_date=local),
        "unplanned": service.unplanned_tasks(actor, db),
        "deadlines": service.deadline_tasks(actor, db, local),
        "plans": [service.plan_view(db, p) for p in plans],
        "focus": _focus_session_for_client(focus_view),
        "checkin": checkins.today_checkin(actor, db),
        "summary": summary.today_summary(actor, db),
    }
    if _commit_if_stale(db, [focus_view]):
        # 结算后 current_focus 返回 ended 视图，focus 字段按既有契约仍为 null；
        # 但本次结算标志必须透出，不能把 flag 和结束视图一起吞掉。
        payload["stale_truncated"] = True
    return payload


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
    try:
        result = service.create_plan(actor, db, payload.model_dump(), idempotency_key, strict_deadline=True)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.get("/plans/{plan_id}")
def get_plan(plan_id: int, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return service.get_plan(actor, db, plan_id)


@router.patch("/plans/{plan_id}")
def patch_plan(plan_id: int, payload: PlanPatch, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    try:
        result = service.update_plan(actor, db, plan_id, payload.model_dump(exclude_unset=True))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.delete("/plans/{plan_id}")
def delete_plan(
    plan_id: int,
    payload: PlanDeleteInput | None = None,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    try:
        result = service.delete_plan(
            actor, db, plan_id, payload.model_dump() if payload is not None else {}, idempotency_key
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.get("/tasks")
def get_tasks(
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    local_date: str | None = Query(default=None, alias="date"),
    include_archived: bool = False,
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
):
    day = date.fromisoformat(local_date) if local_date else None
    start_day, end_day = _query_date(start), _query_date(end)
    result = {
        "items": service.list_tasks(
            actor,
            db,
            local_date=day,
            include_archived=include_archived,
            start=start_day,
            end=end_day,
        )
    }
    if start_day is not None and end_day is not None:
        result["backlog"] = service.backlog_tasks(actor, db, start_day, end_day)
    return result


@router.post("/tasks")
def post_task(
    payload: TaskInput,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    try:
        result = service.create_task(actor, db, payload.model_dump(), idempotency_key, strict_deadline=True)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.patch("/tasks/{task_id}")
def patch_task(
    task_id: int,
    payload: TaskPatch,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    try:
        result = service.update_task(actor, db, task_id, payload.model_dump(exclude_unset=True), idempotency_key, strict_deadline=True)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.post("/tasks/{task_id}/complete")
def post_complete(
    task_id: int,
    payload: TaskVersionInput | None = None,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    try:
        result = service.complete_task(actor, db, task_id, payload.expected_version if payload else None)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.post("/tasks/{task_id}/reopen")
def post_reopen(
    task_id: int,
    payload: TaskVersionInput | None = None,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    try:
        result = service.reopen_task(actor, db, task_id, payload.expected_version if payload else None)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.post("/tasks/{task_id}/archive")
def post_archive(
    task_id: int,
    payload: TaskVersionInput | None = None,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    try:
        result = service.archive_task(actor, db, task_id, payload.expected_version if payload else None)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.post("/focus/sessions")
def start_focus(
    payload: FocusInput,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    try:
        result = focus.start_focus(actor, db, payload.duration_minutes, payload.task_id, idempotency_key)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.get("/focus/sessions/current")
def get_current_focus(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    view = focus.current_focus(actor, db)
    payload = {"session": _focus_session_for_client(view)}
    # 失联结算是读路径触发的原子修复；只有本次真的结算时才由路由提交，
    # 普通读取和旧有的 auto-finish 仍然只 flush（见 test_c1_read_endpoint_does_not_commit）。
    if _commit_if_stale(db, [view]):
        payload["stale_truncated"] = True
    return payload


@router.post("/focus/sessions/manual")
def manual_focus(
    payload: ManualFocusInput,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="X-Idempotency-Key"),
):
    try:
        result = focus.log_manual_focus(actor, db, payload.model_dump(), idempotency_key)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.get("/focus/sessions")
def get_sessions(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    items = focus.list_sessions(actor, db)
    payload = {"items": items}
    # 列表读取与 current/today 使用同一判定：只有发生失联结算才提交。
    if _commit_if_stale(db, items):
        payload["stale_truncated"] = True
    return payload


@router.post("/focus/sessions/{session_id}/transition")
def post_transition(
    session_id: int,
    payload: FocusTransition,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    try:
        result = focus.transition(actor, db, session_id, payload.action, payload.expected_version)
        db.commit()
        if result.get("status") != "running":
            from app.core.redis_bus import get_bus
            try:
                get_bus().focus_revoke(session_id, actor.user_id, actor.school_id or 3442, clock.now().timestamp())
            except Exception:
                pass
    except Exception:
        db.rollback()
        raise
    return result


class FocusHeartbeatInput(BaseModel):
    session_id: int = Field(gt=0)
    enabled: bool = True


@router.post("/study/focus/heartbeat")
def focus_heartbeat(payload: FocusHeartbeatInput, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    return focus.heartbeat(actor, db, payload.session_id, payload.enabled)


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
    try:
        result = checkins.check_in(actor, db, payload.note, payload.share_note, idempotency_key)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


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
