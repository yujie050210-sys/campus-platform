"""学习计划与任务：今日任务是 scheduled_date 的视图，不另存一份待办。

B03-02：公开写函数只 flush，不 commit/rollback（事务由 HTTP 写路由统一拥有）；
写入口（update_plan/delete_plan/update_task/complete/reopen/archive）全 CAS——expected_version
必填、SQL 条件更新 WHERE id AND owner_id AND version、rowcount==0 重读区分 404/409；
归档计划保护；重复 complete/reopen 不新增事件。幂等经 replay/remember 兼容包装走
原子 claim/finish。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta, timezone
from uuid import uuid4

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.auth.service import Actor
from app.core.clock import LOCAL_TZ, clock, iso
from app.core import db_locks
from app.core.errors import AppError, conflict, invalid, not_found
from app.core.idempotency import remember, replay
from app.db.models import DailyCheckin, FocusSession, StudyPlan, StudyTask, TaskEvent, UserPreference, PersonalWikiPage


def _sync_write_guard(db: Session, user_id: int) -> None:
    """Acquire the database write domain without ending the caller's transaction."""
    try:
        if db.get_bind().dialect.name == "sqlite":
            conn = db.connection()
            if not conn.connection.dbapi_connection.in_transaction:
                conn.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            db_locks.lock_sync_domain(db, user_id)
    except OperationalError as exc:
        if db_locks.is_lock_contention(exc):
            raise conflict("该资源正在处理中，请稍后重试", "MUTATION_IN_PROGRESS")
        raise


def _next_sync_seq(db: Session, user_id: int, count: int = 1) -> list[int]:
    """Allocate from the durable preference watermark; caller must hold the guard."""
    if count <= 0:
        return []
    pref = db.scalar(select(UserPreference).where(UserPreference.user_id == user_id))
    if pref is None:
        base = 0
        for model, owner in ((StudyPlan, StudyPlan.owner_id), (StudyTask, StudyTask.owner_id),
                             (FocusSession, FocusSession.owner_id), (DailyCheckin, DailyCheckin.user_id),
                             (PersonalWikiPage, PersonalWikiPage.owner_id)):
            base = max(base, db.scalar(select(func.max(model.sync_seq)).where(owner == user_id)) or 0)
        pref = UserPreference(user_id=user_id, sync_seq=base + count)
        db.add(pref)
        db.flush()
        db.refresh(pref)
    else:
        base = pref.sync_seq
        pref.sync_seq = base + count
        db.flush()
    return list(range(base + 1, base + count + 1))


def task_view(db: Session, task: StudyTask, plan_title: str | None = None) -> dict:
    if plan_title is None and task.plan_id:
        plan = db.get(StudyPlan, task.plan_id)
        plan_title = plan.title if plan and plan.deleted_at is None else None
    return {
        "id": task.id,
        "plan_id": task.plan_id,
        "plan_title": plan_title,
        "title": task.title,
        "scheduled_date": task.scheduled_date.isoformat(),
        "planned_start_time": task.planned_start_time.strftime("%H:%M:%S") if task.planned_start_time else None,
        "estimated_minutes": task.estimated_minutes,
        "priority": task.priority,
        "status": task.status,
        "kind": task.kind,
        "due_at": iso(task.due_at),
        "version": task.version,
        "completed_at": iso(task.completed_at),
        "is_overdue": task.status == "todo" and task.scheduled_date < clock.local_date(),
    }


def plan_view(db: Session, plan: StudyPlan) -> dict:
    total = db.scalar(select(func.count(StudyTask.id)).where(StudyTask.plan_id == plan.id, StudyTask.deleted_at.is_(None), StudyTask.status != "archived")) or 0
    done = db.scalar(
        select(func.count(StudyTask.id)).where(StudyTask.plan_id == plan.id, StudyTask.deleted_at.is_(None), StudyTask.status == "done")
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
        select(StudyPlan).where(StudyPlan.owner_id == actor.user_id, StudyPlan.deleted_at.is_(None)).order_by(StudyPlan.created_at.desc())
    ).all()
    return [plan_view(db, p) for p in plans]


def create_plan(actor: Actor, db: Session, payload: dict, key: str | None, *, strict_deadline: bool = False) -> dict:
    _sync_write_guard(db, actor.user_id)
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

    tasks_payload = [item for item in (payload.get("tasks") or []) if (item.get("title") or "").strip()]
    seqs = _next_sync_seq(db, actor.user_id, 1 + len(tasks_payload))
    plan = StudyPlan(
        client_uuid=str(uuid4()), sync_seq=seqs[0],
        owner_id=actor.user_id,
        title=title[:120],
        goal=(payload.get("goal") or "")[:2000],
        start_date=start,
        end_date=end,
        daily_minutes=daily_minutes,
    )
    db.add(plan)
    db.flush()

    created: list[StudyTask] = []
    for index, item in enumerate(tasks_payload, 1):
        task_title = (item.get("title") or "").strip()
        if not task_title:
            continue
        kind, due = _task_deadline(item.get("kind", "task"), item.get("due_at"), strict_deadline)
        scheduled = _parse_date(item.get("scheduled_date")) or (clock.local_date(due) if kind == "deadline" and due else start)
        if not (start <= scheduled <= end):
            raise invalid(f"任务「{task_title}」的日期不在计划区间内")
        task = StudyTask(
            client_uuid=str(uuid4()), sync_seq=seqs[index],
            owner_id=actor.user_id,
            plan_id=plan.id,
            title=task_title[:160],
            scheduled_date=scheduled,
            kind=kind,
            due_at=due,
            planned_start_time=_parse_time(item.get("planned_start_time")),
            estimated_minutes=max(5, min(480, int(item.get("estimated_minutes") or 25))),
            priority=item.get("priority") if item.get("priority") in {"low", "normal", "high"} else "normal",
        )
        db.add(task)
        created.append(task)
    db.flush()
    result = {"plan": plan_view(db, plan), "tasks": [task_view(db, t, plan.title) for t in created]}
    remember(db, key, actor.user_id, "plan.create", payload, result)
    db.flush()
    return result


def get_plan(actor: Actor, db: Session, plan_id: int) -> dict:
    plan = _owned_plan(actor, db, plan_id)
    tasks = db.scalars(
        select(StudyTask).where(StudyTask.plan_id == plan.id, StudyTask.deleted_at.is_(None)).order_by(StudyTask.scheduled_date, StudyTask.id)
    ).all()
    grouped: dict[str, list[dict]] = {}
    for task in tasks:
        grouped.setdefault(task.scheduled_date.isoformat(), []).append(task_view(db, task, plan.title))
    return {"plan": plan_view(db, plan), "groups": [{"date": d, "tasks": t} for d, t in sorted(grouped.items())]}


def update_plan(actor: Actor, db: Session, plan_id: int, payload: dict) -> dict:
    _sync_write_guard(db, actor.user_id)
    expected = _coerce_version(payload.get("expected_version"))
    plan = _owned_plan(actor, db, plan_id)
    if expected != plan.version:
        raise conflict("计划已被修改，请刷新后重试", "VERSION_CONFLICT")

    values: dict = {}
    if payload.get("title"):
        values["title"] = payload["title"].strip()[:120]
    if "goal" in payload:
        values["goal"] = (payload.get("goal") or "")[:2000]
    if payload.get("status") in {"active", "archived"}:
        values["status"] = payload["status"]
    for name in ("start_date", "end_date"):
        if name in payload:
            values[name] = _parse_date(payload[name])
    if "daily_minutes" in payload:
        minutes = payload["daily_minutes"]
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 10 <= minutes <= 600:
            raise invalid("每日可用时间应在 10–600 分钟之间")
        values["daily_minutes"] = minutes
    if values.get("end_date", plan.end_date) < values.get("start_date", plan.start_date):
        raise invalid("结束日期不能早于开始日期")
    if not values:
        return plan_view(db, plan)

    values["updated_at"] = clock.now().replace(tzinfo=None)
    values["sync_seq"] = _next_sync_seq(db, actor.user_id)[0]
    if not _cas_bump(db, StudyPlan, plan_id, actor.user_id, expected, values):
        _cas_fail(db, StudyPlan, plan_id, actor.user_id, "计划已被修改，请刷新后重试")
    db.refresh(plan)
    db.flush()
    return plan_view(db, plan)


def delete_plan(actor: Actor, db: Session, plan_id: int, payload: dict, key: str | None = None) -> dict:
    """CAS 删除计划：只删计划行，任务解绑（version+1、不产事件），其余历史全保留。"""
    _sync_write_guard(db, actor.user_id)
    target = f"plan:{plan_id}"
    cached = replay(db, key, actor.user_id, "plan.delete", payload, target=target)
    if cached:
        return cached
    expected = _coerce_version(payload.get("expected_version"))
    now = clock.now().replace(tzinfo=None)

    # 先解绑：SQL 条件更新会真正把 plan_id 置 NULL 并 version+1；若随后条件删除
    # rowcount==0，路由会整体回滚，不留下任何变更。必须显式解绑而不是依赖外键
    # ON DELETE SET NULL，否则版本号不会递增。
    _owned_plan(actor, db, plan_id)
    task_ids = db.scalars(select(StudyTask.id).where(
        StudyTask.plan_id == plan_id, StudyTask.owner_id == actor.user_id).order_by(StudyTask.id)).all()
    seqs = _next_sync_seq(db, actor.user_id, len(task_ids))
    for task_id, seq in zip(task_ids, seqs):
        db.execute(update(StudyTask).where(StudyTask.id == task_id).values(
            plan_id=None, updated_at=now, version=StudyTask.version + 1, sync_seq=seq)
            .execution_options(synchronize_session=False))
    unbound = len(task_ids)
    deleted = db.execute(
        delete(StudyPlan)
        .where(StudyPlan.id == plan_id, StudyPlan.owner_id == actor.user_id, StudyPlan.version == expected)
        .execution_options(synchronize_session=False)
    ).rowcount
    if deleted != 1:
        db.expire_all()
        plan = db.get(StudyPlan, plan_id)
        if plan is None or plan.owner_id != actor.user_id:
            raise not_found("该计划不存在或已不可访问")
        raise conflict("计划已被修改，请刷新后重试", "VERSION_CONFLICT")

    result = {"plan_id": plan_id, "deleted": True, "unbound_tasks": unbound}
    remember(db, key, actor.user_id, "plan.delete", payload, result, target=target)
    db.flush()
    return result


def create_task(actor: Actor, db: Session, payload: dict, key: str | None, *, strict_deadline: bool = False) -> dict:
    _sync_write_guard(db, actor.user_id)
    cached = replay(db, key, actor.user_id, "task.create", payload)
    if cached:
        return cached
    title = (payload.get("title") or "").strip()
    if not title:
        raise invalid("请填写任务名称")
    plan_id = payload.get("plan_id")
    if plan_id:
        plan = _owned_plan(actor, db, int(plan_id))
        if plan.status == "archived":
            raise conflict("计划已归档，不能新增任务", "PLAN_ARCHIVED")
    kind, due = _task_deadline(payload.get("kind", "task"), payload.get("due_at"), strict_deadline)
    scheduled = _parse_date(payload.get("scheduled_date")) or (clock.local_date(due) if kind == "deadline" and due else clock.local_date())
    task = StudyTask(
        client_uuid=str(uuid4()), sync_seq=_next_sync_seq(db, actor.user_id)[0],
        owner_id=actor.user_id,
        plan_id=int(plan_id) if plan_id else None,
        title=title[:160],
        scheduled_date=scheduled,
        kind=kind,
        due_at=due,
        planned_start_time=_parse_time(payload.get("planned_start_time")),
        estimated_minutes=max(5, min(480, int(payload.get("estimated_minutes") or 25))),
        priority=payload.get("priority") if payload.get("priority") in {"low", "normal", "high"} else "normal",
    )
    db.add(task)
    db.flush()
    result = task_view(db, task)
    remember(db, key, actor.user_id, "task.create", payload, result)
    db.flush()
    return result


def update_task(actor: Actor, db: Session, task_id: int, payload: dict, key: str | None = None, *,
                completed_at: datetime | None = None, event_local_date: date | None = None,
                strict_deadline: bool = False) -> dict:
    _sync_write_guard(db, actor.user_id)
    # 资源目标必须进幂等指纹：同 key 换 target → 409 MUTATION_KEY_CONFLICT，
    # 不得回放另一任务的结果；因此 replay 可以安全地先于归属/CAS 检查。
    target = f"task:{task_id}"
    cached = replay(db, key, actor.user_id, "task.update", payload, target=target)
    if cached:
        return cached
    expected = _coerce_version(payload.get("expected_version"))
    task = _owned_task(actor, db, task_id)
    _guard_plan_active(db, task)
    if expected != task.version:
        raise conflict("任务已被修改，请刷新后重新确认", "VERSION_CONFLICT")

    values: dict = {}
    if payload.get("title"):
        values["title"] = payload["title"].strip()[:160]
    if payload.get("scheduled_date"):
        values["scheduled_date"] = _parse_date(payload["scheduled_date"]) or task.scheduled_date
    # 未传字段 ≠ 传 null：只有键存在时才改；传 null 表示清空。
    if "planned_start_time" in payload:
        values["planned_start_time"] = _parse_time(payload.get("planned_start_time"))
    if payload.get("estimated_minutes") is not None:
        values["estimated_minutes"] = max(5, min(480, int(payload["estimated_minutes"])))
    if payload.get("priority") in {"low", "normal", "high"}:
        values["priority"] = payload["priority"]
    if "kind" in payload:
        if payload["kind"] not in {"task", "deadline"}:
            raise invalid("任务类型无效")
        values["kind"] = payload["kind"]
    if "due_at" in payload:
        values["due_at"] = _parse_due(payload["due_at"])
    _task_deadline(values.get("kind", task.kind), values.get("due_at", task.due_at), strict_deadline)
    if "plan_id" in payload:
        if payload["plan_id"] is not None:
            destination = _owned_plan(actor, db, int(payload["plan_id"]))
            if destination.status == "archived":
                raise conflict("计划已归档，任务不可修改", "PLAN_ARCHIVED")
        values["plan_id"] = payload["plan_id"]

    previous = task.status
    new_status = payload.get("status")
    event_kind: str | None = None
    if new_status in {"todo", "done", "archived"} and new_status != task.status:
        values["status"] = new_status
        if new_status == "done":
            values["completed_at"] = completed_at if completed_at is not None else clock.now().replace(tzinfo=None)
            if previous != "done":
                event_kind = "completed"
        elif new_status == "todo":
            values["completed_at"] = None
            if previous == "done":
                event_kind = "reopened"

    if not values:
        result = task_view(db, task)
        remember(db, key, actor.user_id, "task.update", payload, result, target=target)
        db.flush()
        return result

    values["updated_at"] = clock.now().replace(tzinfo=None)
    values["sync_seq"] = _next_sync_seq(db, actor.user_id)[0]
    if not _cas_bump(db, StudyTask, task_id, actor.user_id, expected, values):
        _cas_fail(db, StudyTask, task_id, actor.user_id, "任务已被修改，请刷新后重新确认")
    db.refresh(task)
    if event_kind:
        db.add(TaskEvent(task_id=task.id, owner_id=task.owner_id, kind=event_kind, local_date=event_local_date or clock.local_date()))
    db.flush()
    result = task_view(db, task)
    remember(db, key, actor.user_id, "task.update", payload, result, target=target)
    db.flush()
    return result


def complete_task(actor: Actor, db: Session, task_id: int, expected_version=None, *,
                  completed_at: datetime | None = None, event_local_date: date | None = None) -> dict:
    """重复完成不新增完成事件；CAS 条件更新，版本每次状态变更 +1。"""
    _sync_write_guard(db, actor.user_id)
    expected = _coerce_version(expected_version)
    task = _owned_task(actor, db, task_id)
    _guard_plan_active(db, task)
    if expected != task.version:
        raise conflict("任务已被修改，请刷新后重新确认", "VERSION_CONFLICT")
    if task.status == "done":
        return {"task": task_view(db, task), "created_event": False}

    now = clock.now().replace(tzinfo=None)
    if not _cas_bump(db, StudyTask, task_id, actor.user_id, expected, {"status": "done", "completed_at": completed_at if completed_at is not None else now, "updated_at": now, "sync_seq": _next_sync_seq(db, actor.user_id)[0]}):
        _cas_fail(db, StudyTask, task_id, actor.user_id, "任务已被修改，请刷新后重新确认")
    db.refresh(task)
    db.add(TaskEvent(task_id=task.id, owner_id=task.owner_id, kind="completed", local_date=event_local_date or clock.local_date()))
    db.flush()
    return {"task": task_view(db, task), "created_event": True}


def reopen_task(actor: Actor, db: Session, task_id: int, expected_version=None) -> dict:
    _sync_write_guard(db, actor.user_id)
    expected = _coerce_version(expected_version)
    task = _owned_task(actor, db, task_id)
    _guard_plan_active(db, task)
    if expected != task.version:
        raise conflict("任务已被修改，请刷新后重新确认", "VERSION_CONFLICT")
    if task.status != "done":
        return task_view(db, task)

    now = clock.now().replace(tzinfo=None)
    if not _cas_bump(db, StudyTask, task_id, actor.user_id, expected, {"status": "todo", "completed_at": None, "updated_at": now, "sync_seq": _next_sync_seq(db, actor.user_id)[0]}):
        _cas_fail(db, StudyTask, task_id, actor.user_id, "任务已被修改，请刷新后重新确认")
    db.refresh(task)
    db.add(TaskEvent(task_id=task.id, owner_id=task.owner_id, kind="reopened", local_date=clock.local_date()))
    db.flush()
    return task_view(db, task)


def archive_task(actor: Actor, db: Session, task_id: int, expected_version=None) -> dict:
    _sync_write_guard(db, actor.user_id)
    expected = _coerce_version(expected_version)
    task = _owned_task(actor, db, task_id)
    _guard_plan_active(db, task)
    if expected != task.version:
        raise conflict("任务已被修改，请刷新后重新确认", "VERSION_CONFLICT")
    if task.status == "archived":
        return task_view(db, task)

    now = clock.now().replace(tzinfo=None)
    if not _cas_bump(db, StudyTask, task_id, actor.user_id, expected, {"status": "archived", "updated_at": now, "sync_seq": _next_sync_seq(db, actor.user_id)[0]}):
        _cas_fail(db, StudyTask, task_id, actor.user_id, "任务已被修改，请刷新后重新确认")
    db.refresh(task)
    db.flush()
    return task_view(db, task)


def list_tasks(
    actor: Actor,
    db: Session,
    local_date: date | None = None,
    include_archived: bool = False,
    start: date | None = None,
    end: date | None = None,
) -> list[dict]:
    """任务查询：start/end 双端齐全时按闭区间筛选；任一为空保持既有行为。"""
    ranged = start is not None and end is not None
    if ranged:
        if start > end:
            raise AppError("VALIDATION_ERROR", "开始日期不能晚于结束日期", 400)
        if (end - start).days > 366:
            raise AppError("VALIDATION_ERROR", "查询区间不能超过 366 天", 400)
    stmt = select(StudyTask).where(StudyTask.owner_id == actor.user_id, StudyTask.deleted_at.is_(None))
    if ranged:
        stmt = stmt.where(StudyTask.scheduled_date >= start, StudyTask.scheduled_date <= end)
    elif local_date:
        stmt = stmt.where(StudyTask.scheduled_date == local_date)
    if not include_archived:
        stmt = stmt.where(StudyTask.status != "archived")
    tasks = db.scalars(stmt.order_by(StudyTask.scheduled_date, StudyTask.priority.desc(), StudyTask.id)).all()
    titles: dict[int, str] = {}
    plan_ids = {t.plan_id for t in tasks if t.plan_id}
    if plan_ids:
        for plan in db.scalars(select(StudyPlan).where(StudyPlan.id.in_(plan_ids), StudyPlan.deleted_at.is_(None))):
            titles[plan.id] = plan.title
    return [task_view(db, t, titles.get(t.plan_id or 0)) for t in tasks]


def deadline_tasks(actor: Actor, db: Session, today: date) -> list[dict]:
    lower = clock.local_midnight(today - timedelta(days=7)).replace(tzinfo=None)
    upper = clock.local_midnight(today + timedelta(days=8)).replace(tzinfo=None)
    rows = db.scalars(select(StudyTask).where(
        StudyTask.owner_id == actor.user_id, StudyTask.deleted_at.is_(None),
        StudyTask.status == "todo", StudyTask.kind == "deadline",
        StudyTask.due_at >= lower, StudyTask.due_at < upper,
    ).order_by(StudyTask.due_at, StudyTask.id)).all()
    return [task_view(db, row) for row in rows]


def backlog_tasks(actor: Actor, db: Session, start: date, end: date) -> list[dict]:
    rows = db.scalars(select(StudyTask).where(
        StudyTask.owner_id == actor.user_id, StudyTask.deleted_at.is_(None), StudyTask.status == "todo",
        or_(StudyTask.scheduled_date < start, and_(
            StudyTask.scheduled_date >= start, StudyTask.scheduled_date <= end,
            StudyTask.plan_id.is_(None), StudyTask.planned_start_time.is_(None),
        )),
    ).order_by(StudyTask.scheduled_date, StudyTask.id)).all()
    return [task_view(db, row) for row in rows]


def _parse_due(raw) -> datetime | None:
    if raw is None:
        return None
    try:
        due = datetime.fromisoformat(raw.replace("Z", "+00:00")) if isinstance(raw, str) else raw
        if not isinstance(due, datetime):
            raise ValueError
        if due.tzinfo is None:
            # Naive strings are business-local; datetimes from sync/DB are UTC.
            if isinstance(raw, str):
                due = due.replace(tzinfo=LOCAL_TZ)
            else:
                return due
        return due.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, TypeError, OverflowError) as exc:
        raise invalid("截止时间格式无效") from exc


def _task_deadline(kind, raw_due, required: bool) -> tuple[str, datetime | None]:
    if kind not in {"task", "deadline"}:
        raise invalid("任务类型无效")
    due = _parse_due(raw_due)
    if required and kind == "deadline" and due is None:
        raise invalid("DDL 必须填写截止时间")
    return kind, due


def unplanned_tasks(actor: Actor, db: Session) -> list[dict]:
    tasks = db.scalars(
        select(StudyTask).where(
            StudyTask.owner_id == actor.user_id,
            StudyTask.plan_id.is_(None),
            StudyTask.deleted_at.is_(None),
            StudyTask.status != "archived",
        ).order_by(StudyTask.scheduled_date)
    ).all()
    return [task_view(db, t) for t in tasks]


# ---------------------------------------------------------------------------
# CAS 与版本工具（只 flush，不 commit/rollback）
# ---------------------------------------------------------------------------
def _coerce_version(value) -> int:
    if value is None:
        raise AppError("VERSION_REQUIRED", "缺少 expected_version，请刷新后重试", 400)
    if isinstance(value, bool) or not isinstance(value, int):
        raise AppError("VALIDATION_ERROR", "expected_version 必须为整数", 400)
    return value


def _cas_bump(db: Session, model, obj_id: int, owner_id: int, expected: int, values: dict) -> bool:
    """SQL 条件更新：WHERE id AND owner_id AND version，version=version+1。"""
    stmt = (
        update(model)
        .where(model.id == obj_id, model.owner_id == owner_id, model.version == expected)
        .values(version=model.version + 1, **values)
    )
    return db.execute(stmt).rowcount == 1


def _cas_fail(db: Session, model, obj_id: int, owner_id: int, message: str) -> None:
    """rowcount==0 重读区分 404（不存在/非本人）与 409 VERSION_CONFLICT。"""
    db.expire_all()
    obj = db.get(model, obj_id)
    if obj is None or obj.owner_id != owner_id:
        raise not_found("该记录不存在或已不可访问")
    raise conflict(message, "VERSION_CONFLICT")


def _guard_plan_active(db: Session, task: StudyTask) -> None:
    if task.plan_id:
        plan = db.get(StudyPlan, task.plan_id)
        if plan is not None and plan.status == "archived":
            raise conflict("计划已归档，任务不可修改", "PLAN_ARCHIVED")


def _owned_task(actor: Actor, db: Session, task_id: int) -> StudyTask:
    task = db.get(StudyTask, task_id)
    if task is None or task.owner_id != actor.user_id or task.deleted_at is not None:
        raise not_found("该任务不存在或已不可访问")
    return task


def _owned_plan(actor: Actor, db: Session, plan_id: int) -> StudyPlan:
    plan = db.get(StudyPlan, plan_id)
    if plan is None or plan.owner_id != actor.user_id or plan.deleted_at is not None:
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


_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$")


def _parse_time(value) -> time | None:
    """严格解析 HH:MM / HH:MM:SS（24 小时制）；null 清空，其余非法一律 400。"""
    if value is None:
        return None
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        raise AppError("VALIDATION_ERROR", "时间格式应为 HH:MM 或 HH:MM:SS（24 小时制）", 400)
    hour, minute, *second = value.split(":")
    return time(int(hour), int(minute), int(second[0]) if second else 0)


def json_dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)
