"""学习计划与任务：今日任务是 scheduled_date 的视图，不另存一份待办。"""
from __future__ import annotations

import json
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.service import Actor
from app.core.clock import clock, iso
from app.core.errors import conflict, invalid, not_found
from app.core.idempotency import remember, replay
from app.db.models import StudyPlan, StudyTask, TaskEvent


def task_view(db: Session, task: StudyTask, plan_title: str | None = None) -> dict:
    if plan_title is None and task.plan_id:
        plan = db.get(StudyPlan, task.plan_id)
        plan_title = plan.title if plan else None
    return {
        "id": task.id,
        "plan_id": task.plan_id,
        "plan_title": plan_title,
        "title": task.title,
        "scheduled_date": task.scheduled_date.isoformat(),
        "estimated_minutes": task.estimated_minutes,
        "priority": task.priority,
        "status": task.status,
        "version": task.version,
        "completed_at": iso(task.completed_at),
        "is_overdue": task.status == "todo" and task.scheduled_date < clock.local_date(),
    }


def plan_view(db: Session, plan: StudyPlan) -> dict:
    total = db.scalar(select(func.count(StudyTask.id)).where(StudyTask.plan_id == plan.id, StudyTask.status != "archived")) or 0
    done = db.scalar(
        select(func.count(StudyTask.id)).where(StudyTask.plan_id == plan.id, StudyTask.status == "done")
    ) or 0
    return {
        "id": plan.id,
        "title": plan.title,
        "goal": plan.goal,
        "start_date": plan.start_date.isoformat(),
        "end_date": plan.end_date.isoformat(),
        "daily_minutes": plan.daily_minutes,
        "status": plan.status,
        "version": plan.version,
        "created_at": iso(plan.created_at),
        "task_total": total,
        "task_done": done,
    }


def list_plans(actor: Actor, db: Session) -> list[dict]:
    plans = db.scalars(
        select(StudyPlan).where(StudyPlan.owner_id == actor.user_id).order_by(StudyPlan.created_at.desc())
    ).all()
    return [plan_view(db, p) for p in plans]


def create_plan(actor: Actor, db: Session, payload: dict, key: str | None) -> dict:
    cached = replay(db, key, actor.user_id, "plan.create", payload)
    if cached:
        return cached

    title = (payload.get("title") or "").strip()
    if not title:
        raise invalid("请填写计划名称")
    start = _parse_date(payload.get("start_date")) or clock.local_date()
    end = _parse_date(payload.get("end_date")) or start
    if end < start:
        raise invalid("结束日期不能早于开始日期")
    daily_minutes = int(payload.get("daily_minutes") or 60)
    if not 10 <= daily_minutes <= 600:
        raise invalid("每日可用时间应在 10–600 分钟之间")

    plan = StudyPlan(
        owner_id=actor.user_id,
        title=title[:120],
        goal=(payload.get("goal") or "")[:2000],
        start_date=start,
        end_date=end,
        daily_minutes=daily_minutes,
    )
    db.add(plan)
    db.flush()

    tasks_payload = payload.get("tasks") or []
    created: list[StudyTask] = []
    for item in tasks_payload:
        task_title = (item.get("title") or "").strip()
        if not task_title:
            continue
        scheduled = _parse_date(item.get("scheduled_date")) or start
        if not (start <= scheduled <= end):
            raise invalid(f"任务「{task_title}」的日期不在计划区间内")
        task = StudyTask(
            owner_id=actor.user_id,
            plan_id=plan.id,
            title=task_title[:160],
            scheduled_date=scheduled,
            estimated_minutes=max(5, min(480, int(item.get("estimated_minutes") or 25))),
            priority=item.get("priority") if item.get("priority") in {"low", "normal", "high"} else "normal",
        )
        db.add(task)
        created.append(task)
    db.flush()
    result = {"plan": plan_view(db, plan), "tasks": [task_view(db, t, plan.title) for t in created]}
    remember(db, key, actor.user_id, "plan.create", payload, result)
    db.commit()
    return result


def get_plan(actor: Actor, db: Session, plan_id: int) -> dict:
    plan = _owned_plan(actor, db, plan_id)
    tasks = db.scalars(
        select(StudyTask).where(StudyTask.plan_id == plan.id).order_by(StudyTask.scheduled_date, StudyTask.id)
    ).all()
    grouped: dict[str, list[dict]] = {}
    for task in tasks:
        grouped.setdefault(task.scheduled_date.isoformat(), []).append(task_view(db, task, plan.title))
    return {"plan": plan_view(db, plan), "groups": [{"date": d, "tasks": t} for d, t in sorted(grouped.items())]}


def update_plan(actor: Actor, db: Session, plan_id: int, payload: dict) -> dict:
    plan = _owned_plan(actor, db, plan_id)
    expected = payload.get("expected_version")
    if expected is not None and int(expected) != plan.version:
        raise conflict("计划已被修改，请刷新后重试", "VERSION_CONFLICT")
    if payload.get("title"):
        plan.title = payload["title"].strip()[:120]
    if "goal" in payload:
        plan.goal = (payload.get("goal") or "")[:2000]
    if payload.get("status") in {"active", "archived"}:
        plan.status = payload["status"]
    plan.version += 1
    db.commit()
    return plan_view(db, plan)


def create_task(actor: Actor, db: Session, payload: dict, key: str | None) -> dict:
    cached = replay(db, key, actor.user_id, "task.create", payload)
    if cached:
        return cached
    title = (payload.get("title") or "").strip()
    if not title:
        raise invalid("请填写任务名称")
    plan_id = payload.get("plan_id")
    if plan_id:
        _owned_plan(actor, db, int(plan_id))
    scheduled = _parse_date(payload.get("scheduled_date")) or clock.local_date()
    task = StudyTask(
        owner_id=actor.user_id,
        plan_id=int(plan_id) if plan_id else None,
        title=title[:160],
        scheduled_date=scheduled,
        estimated_minutes=max(5, min(480, int(payload.get("estimated_minutes") or 25))),
        priority=payload.get("priority") if payload.get("priority") in {"low", "normal", "high"} else "normal",
    )
    db.add(task)
    db.flush()
    result = task_view(db, task)
    remember(db, key, actor.user_id, "task.create", payload, result)
    db.commit()
    return result


def update_task(actor: Actor, db: Session, task_id: int, payload: dict, key: str | None = None) -> dict:
    cached = replay(db, key, actor.user_id, "task.update", payload)
    if cached:
        return cached
    task = _owned_task(actor, db, task_id)
    expected = payload.get("expected_version")
    if expected is not None and int(expected) != task.version:
        raise conflict("任务已被修改，请刷新后重新确认", "VERSION_CONFLICT")

    changed = False
    if payload.get("title"):
        task.title = payload["title"].strip()[:160]
        changed = True
    if payload.get("scheduled_date"):
        task.scheduled_date = _parse_date(payload["scheduled_date"]) or task.scheduled_date
        changed = True
    if payload.get("estimated_minutes") is not None:
        task.estimated_minutes = max(5, min(480, int(payload["estimated_minutes"])))
        changed = True
    if payload.get("priority") in {"low", "normal", "high"}:
        task.priority = payload["priority"]
        changed = True

    new_status = payload.get("status")
    if new_status in {"todo", "done", "archived"} and new_status != task.status:
        _apply_status(db, task, new_status)
        changed = True

    if changed:
        task.version += 1
        db.commit()
    result = task_view(db, task)
    remember(db, key, actor.user_id, "task.update", payload, result)
    db.commit()
    return result


def complete_task(actor: Actor, db: Session, task_id: int) -> dict:
    """重复完成不新增完成事件。"""
    task = _owned_task(actor, db, task_id)
    if task.status == "done":
        return {"task": task_view(db, task), "created_event": False}
    _apply_status(db, task, "done")
    task.version += 1
    db.commit()
    return {"task": task_view(db, task), "created_event": True}


def reopen_task(actor: Actor, db: Session, task_id: int) -> dict:
    task = _owned_task(actor, db, task_id)
    if task.status == "done":
        _apply_status(db, task, "todo")
        task.version += 1
        db.commit()
    return task_view(db, task)


def archive_task(actor: Actor, db: Session, task_id: int) -> dict:
    task = _owned_task(actor, db, task_id)
    if task.status != "archived":
        task.status = "archived"
        task.version += 1
        db.commit()
    return task_view(db, task)


def list_tasks(actor: Actor, db: Session, local_date: date | None = None, include_archived: bool = False) -> list[dict]:
    stmt = select(StudyTask).where(StudyTask.owner_id == actor.user_id)
    if local_date:
        stmt = stmt.where(StudyTask.scheduled_date == local_date)
    if not include_archived:
        stmt = stmt.where(StudyTask.status != "archived")
    tasks = db.scalars(stmt.order_by(StudyTask.scheduled_date, StudyTask.priority.desc(), StudyTask.id)).all()
    titles: dict[int, str] = {}
    plan_ids = {t.plan_id for t in tasks if t.plan_id}
    if plan_ids:
        for plan in db.scalars(select(StudyPlan).where(StudyPlan.id.in_(plan_ids))):
            titles[plan.id] = plan.title
    return [task_view(db, t, titles.get(t.plan_id or 0)) for t in tasks]


def unplanned_tasks(actor: Actor, db: Session) -> list[dict]:
    tasks = db.scalars(
        select(StudyTask).where(
            StudyTask.owner_id == actor.user_id,
            StudyTask.plan_id.is_(None),
            StudyTask.status != "archived",
        ).order_by(StudyTask.scheduled_date)
    ).all()
    return [task_view(db, t) for t in tasks]


def _apply_status(db: Session, task: StudyTask, status: str) -> None:
    previous = task.status
    task.status = status
    if status == "done":
        task.completed_at = clock.now().replace(tzinfo=None)
        if previous != "done":
            db.add(
                TaskEvent(
                    task_id=task.id,
                    owner_id=task.owner_id,
                    kind="completed",
                    local_date=clock.local_date(),
                )
            )
    elif status == "todo":
        task.completed_at = None
        if previous == "done":
            db.add(
                TaskEvent(task_id=task.id, owner_id=task.owner_id, kind="reopened", local_date=clock.local_date())
            )


def _owned_task(actor: Actor, db: Session, task_id: int) -> StudyTask:
    task = db.get(StudyTask, task_id)
    if task is None or task.owner_id != actor.user_id:
        raise not_found("该任务不存在或已不可访问")
    return task


def _owned_plan(actor: Actor, db: Session, plan_id: int) -> StudyPlan:
    plan = db.get(StudyPlan, plan_id)
    if plan is None or plan.owner_id != actor.user_id:
        raise not_found("该计划不存在或已不可访问")
    return plan


def _parse_date(value) -> date | None:
    if not value:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise invalid("日期格式应为 YYYY-MM-DD") from exc


def json_dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)
