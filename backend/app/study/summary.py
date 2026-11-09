"""真实学习统计：任务完成、专注秒数、完整番茄与打卡分别来自各自事实。"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.service import Actor
from app.core.clock import clock, iso, split_intervals_by_local_date, to_local
from app.db.models import DailyCheckin, FocusInterval, FocusSession, StudyPlan, StudyTask, TaskEvent
from app.study.checkins import get_streak


def _range(start: date, end: date) -> list[date]:
    if end < start:
        start, end = end, start
    if (end - start).days > 366:
        start = end - timedelta(days=366)
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def study_summary(actor: Actor, db: Session, start: date, end: date) -> dict:
    days = _range(start, end)
    start_at = clock.local_midnight(days[0])
    end_at = clock.local_midnight(days[-1] + timedelta(days=1))

    focus_by_day: dict[date, int] = {}
    sessions = db.scalars(
        select(FocusSession).where(
            FocusSession.owner_id == actor.user_id,
            FocusSession.status.in_(("completed", "cancelled", "running", "paused")),
            FocusSession.started_at < end_at,
        )
    ).all()
    full_pomodoros = 0
    for session in sessions:
        intervals = db.scalars(
            select(FocusInterval).where(FocusInterval.session_id == session.id).order_by(FocusInterval.id)
        ).all()
        pairs = [(i.start_at, i.end_at) for i in intervals if i.end_at > i.start_at]
        if not pairs:
            continue
        cap = session.target_minutes * 60
        split = split_intervals_by_local_date(pairs)
        used = 0
        for day, seconds in sorted(split.items()):
            if day not in days:
                continue
            allowance = max(0, min(seconds, cap - used))
            if allowance:
                focus_by_day[day] = focus_by_day.get(day, 0) + allowance
                used += allowance
        # 只有在统计区间内真的做满目标时长的会话才算「完整番茄」，
        # 否则把区间外的旧会话也算进来会让今日数字虚高。
        if session.status == "completed" and used >= cap:
            full_pomodoros += 1

    task_rows = db.scalars(
        select(TaskEvent).where(
            TaskEvent.owner_id == actor.user_id,
            TaskEvent.kind == "completed",
            TaskEvent.local_date >= days[0],
            TaskEvent.local_date <= days[-1],
        )
    ).all()
    tasks_by_day: dict[date, int] = {}
    for event in task_rows:
        tasks_by_day[event.local_date] = tasks_by_day.get(event.local_date, 0) + 1

    checkin_days = set(
        db.scalars(
            select(DailyCheckin.local_date).where(
                DailyCheckin.user_id == actor.user_id,
                DailyCheckin.local_date >= days[0],
                DailyCheckin.local_date <= days[-1],
            )
        ).all()
    )

    items = []
    for day in days:
        items.append(
            {
                "date": day.isoformat(),
                "focus_seconds": focus_by_day.get(day, 0),
                "tasks_done": tasks_by_day.get(day, 0),
                "checked_in": day in checkin_days,
            }
        )

    todo_tasks = db.scalar(
        select(func.count(StudyTask.id)).where(StudyTask.owner_id == actor.user_id, StudyTask.status == "todo")
    ) or 0
    active_plans = db.scalar(
        select(func.count(StudyPlan.id)).where(StudyPlan.owner_id == actor.user_id, StudyPlan.status == "active")
    ) or 0

    return {
        "start": days[0].isoformat(),
        "end": days[-1].isoformat(),
        "days": items,
        "totals": {
            "focus_seconds": sum(i["focus_seconds"] for i in items),
            "tasks_done": sum(i["tasks_done"] for i in items),
            "full_pomodoros": full_pomodoros,
            "checkin_days": len(checkin_days),
            "todo_tasks": todo_tasks,
            "active_plans": active_plans,
        },
        "streak": get_streak(actor, db),
    }


def today_summary(actor: Actor, db: Session) -> dict:
    today = clock.local_date()
    summary = study_summary(actor, db, today, today)
    return summary


def recent_sessions(actor: Actor, db: Session, limit: int = 8) -> list[dict]:
    sessions = db.scalars(
        select(FocusSession)
        .where(FocusSession.owner_id == actor.user_id, FocusSession.ended_at.is_not(None))
        .order_by(FocusSession.started_at.desc())
        .limit(limit)
    ).all()
    result = []
    for session in sessions:
        task = db.get(StudyTask, session.task_id) if session.task_id else None
        result.append(
            {
                "id": session.id,
                "status": session.status,
                "target_minutes": session.target_minutes,
                "accumulated_seconds": session.accumulated_seconds,
                "started_at": iso(session.started_at),
                "ended_at": iso(session.ended_at),
                "local_start": to_local(session.started_at).strftime("%m-%d %H:%M"),
                "task_title": task.title if task else None,
            }
        )
    return result
