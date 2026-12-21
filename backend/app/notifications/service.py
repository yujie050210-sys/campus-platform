"""User-scoped notification materialization. The caller owns every transaction."""
from __future__ import annotations

import json
from datetime import datetime, time, timedelta

from sqlalchemy import Date, String, case, cast, exists, func, select, update
from sqlalchemy.orm import Session

from app.academics.service import read_current_calendar
from app.auth.service import Actor, effective_school_id
from app.core.clock import as_utc, clock, iso, to_local
from app.core.errors import invalid, not_found
from app.db.models import (AcademicBellSchedule, AcademicCalendarEvent, CourseMeeting,
                           Document, DocumentVersion, IngestionTask, School, StudyTask,
                           UserNotification, UserPreference)
from app.knowledge.service import _version_applies

KINDS = ("ddl_due", "class_soon", "campus_doc", "system")
SOURCE_LIMIT = 20


def insert_notification(db: Session, user_id: int, kind: str, dedup_key: str,
                        title: str, *, body: str = "", link_path: str = "/today",
                        meta: dict | None = None) -> bool:
    """Database unique key is the race arbiter; never commit the caller's work."""
    if kind not in KINDS or not 1 <= len(dedup_key) <= 128:
        raise invalid("通知类型或去重键无效")
    if (not link_path.startswith("/") or link_path.startswith(("//", "\\\\", "/\\"))
            or len(link_path) > 200):
        raise invalid("通知链接必须是站内路径")
    # Repeated GET with no candidates must perform no writes (including no-op INSERT).
    if db.scalar(select(UserNotification.id).where(UserNotification.user_id == user_id,
                                                  UserNotification.dedup_key == dedup_key)) is not None:
        return False
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    elif dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        raise RuntimeError("Notifications require SQLite or PostgreSQL")
    stmt = insert(UserNotification).values(
        user_id=user_id, kind=kind, dedup_key=dedup_key, title=title[:160], body=body[:500],
        link_path=link_path, meta_json=json.dumps(meta or {}, ensure_ascii=False),
        is_read=False, created_at=as_utc(clock.now()).replace(tzinfo=None),
    ).on_conflict_do_nothing(index_elements=["user_id", "dedup_key"]).returning(UserNotification.id)
    return db.scalar(stmt) is not None


def _not_notified(user_id: int, key):
    return ~exists(select(UserNotification.id).where(UserNotification.user_id == user_id,
                                                     UserNotification.dedup_key == key))


def _ddl_candidates(actor: Actor, db: Session, prefs: UserPreference | None):
    if prefs is not None and not prefs.notify_ddl_enabled:
        return
    today, now = clock.local_date(), as_utc(clock.now())
    lower = today - timedelta(days=7)
    key = "ddl_due:task:" + cast(StudyTask.id, String) + case(
        ((StudyTask.kind == "task") | (StudyTask.due_at <= now.replace(tzinfo=None)), ":overdue:" + today.isoformat()),
        else_=":soon_24h")
    rows = db.scalars(select(StudyTask).where(
        StudyTask.owner_id == actor.user_id, StudyTask.deleted_at.is_(None), StudyTask.status == "todo",
        ((StudyTask.kind == "deadline") &
         (((StudyTask.due_at >= (now - timedelta(days=7)).replace(tzinfo=None)) &
           (StudyTask.due_at <= now.replace(tzinfo=None))) |
          ((StudyTask.due_at > now.replace(tzinfo=None)) &
           (StudyTask.due_at <= (now + timedelta(hours=24)).replace(tzinfo=None))))) |
        ((StudyTask.kind == "task") & (StudyTask.scheduled_date >= lower) & (StudyTask.scheduled_date < today)),
        _not_notified(actor.user_id, key),
    ).order_by(StudyTask.id.desc()).limit(SOURCE_LIMIT))
    for row in rows:
        overdue = row.kind == "task" or as_utc(row.due_at) <= now
        suffix = "overdue:" + today.isoformat() if overdue else "soon_24h"
        yield dict(kind="ddl_due", dedup_key=f"ddl_due:task:{row.id}:{suffix}",
                   title="任务已逾期" if overdue else "任务即将到期", body=row.title,
                   link_path="/today", meta={"task_id": row.id})


def _bell_times(rows, school_id: int) -> dict[tuple[str, int], str]:
    """Per section: school-specific value wins independently of row order."""
    defaults, specific = {}, {}
    for row in rows:
        key = (row.campus, row.section_no)
        if row.school_id == school_id:
            specific[key] = row.start_time
        elif row.school_id is None:
            defaults[key] = row.start_time
    return {**defaults, **specific}


def _class_candidates(actor: Actor, db: Session, prefs: UserPreference | None):
    minutes = prefs.notify_before_class_minutes if prefs is not None else 15
    if minutes <= 0:
        return
    cal = read_current_calendar(actor, db)
    if cal["status"] != "in_term":
        return
    today, local_now = clock.local_date(), to_local(clock.now())
    if db.scalar(select(AcademicCalendarEvent.id).where(
        AcademicCalendarEvent.term == cal["term"], AcademicCalendarEvent.event_date == today,
    )) is not None:
        return
    try:
        custom = json.loads(prefs.custom_period_times_json) if prefs is not None else []
        custom = {int(r["section_no"]): r["start_time"] for r in custom} if isinstance(custom, list) else {}
    except (ValueError, TypeError, KeyError):
        custom = {}
    school_id = effective_school_id(actor)
    schedules = db.scalars(select(AcademicBellSchedule).where(
        (AcademicBellSchedule.school_id == school_id) | AcademicBellSchedule.school_id.is_(None),
    ).order_by(AcademicBellSchedule.school_id.is_not(None), AcademicBellSchedule.id))
    bells = _bell_times(schedules, school_id)
    meetings = db.scalars(select(CourseMeeting).where(
        CourseMeeting.user_id == actor.user_id, CourseMeeting.term == cal["term"],
        CourseMeeting.weekday == today.isoweekday(),
        _not_notified(actor.user_id, "class_soon:" + today.isoformat() + ":" + cast(CourseMeeting.id, String)
                      + ":" + cast(CourseMeeting.section_start, String)),
    ).order_by(CourseMeeting.id.desc()).limit(SOURCE_LIMIT))
    for meeting in meetings:
        try:
            if cal["current_week"] not in {int(v.strip()) for v in meeting.weeks_csv.split(",")}:
                continue
            start = custom.get(meeting.section_start) or bells.get((meeting.campus or "default", meeting.section_start)) or bells.get(("default", meeting.section_start))
            if not start:
                continue
            start_at = datetime.combine(today, time.fromisoformat(start), tzinfo=local_now.tzinfo)
        except (ValueError, TypeError, AttributeError):
            continue
        if not 0 < (start_at - local_now).total_seconds() <= minutes * 60:
            continue
        yield dict(kind="class_soon", dedup_key=f"class_soon:{today}:{meeting.id}:{meeting.section_start}",
                   title="课程即将开始", body=meeting.course_name, link_path="/timetable",
                   meta={"meeting_id": meeting.id, "section_start": meeting.section_start})


def _campus_candidates(actor: Actor, db: Session):
    school_id = effective_school_id(actor)
    school = db.get(School, school_id)
    if school is None or not school.is_active or not school.has_campus_kb:
        return
    today = clock.local_date()
    rows = db.execute(select(Document, DocumentVersion).join(DocumentVersion).where(
        Document.status == "active", Document.scope == "campus",
        Document.school_id == school_id,
        DocumentVersion.status == "published", DocumentVersion.build_state.in_(("succeeded", "ready")),
        DocumentVersion.chunk_count > 0,
        DocumentVersion.effective_at.is_(None) | (DocumentVersion.effective_at <= today),
        DocumentVersion.expires_at.is_(None) | (DocumentVersion.expires_at >= today),
        _not_notified(actor.user_id, "campus_doc:ver:" + cast(DocumentVersion.id, String)),
    ).order_by(DocumentVersion.id.desc()).limit(SOURCE_LIMIT))
    for document, version in rows:
        published = version.published_at or to_local(version.updated_at).date()
        if not today - timedelta(days=14) <= published <= today or not _version_applies(actor, version):
            continue
        yield dict(kind="campus_doc", dedup_key=f"campus_doc:ver:{version.id}", title="校园资料已发布",
                   body=document.title, link_path=f"/library/{document.id}",
                   meta={"document_id": document.id, "version_id": version.id})


def _admin_candidates(actor: Actor, db: Session):
    rows = db.execute(select(DocumentVersion.id, Document.title).join(Document).where(
        Document.scope == "campus", Document.status == "active", DocumentVersion.status == "ready", Document.school_id == effective_school_id(actor),
        _not_notified(actor.user_id, "system:admin_pending_ver:" + cast(DocumentVersion.id, String)),
    ).order_by(DocumentVersion.id.desc()).limit(SOURCE_LIMIT))
    count = 0
    for ident, title in rows:
        count += 1
        yield dict(kind="system", dedup_key=f"system:admin_pending_ver:{ident}", title="校园资料待审核",
                   body=title, link_path="/admin/documents", meta={"version_id": ident})
    if count >= SOURCE_LIMIT:
        return
    rows = db.execute(select(IngestionTask.id, IngestionTask.version_id, Document.title)
                      .select_from(IngestionTask)
                      .join(DocumentVersion, IngestionTask.version_id == DocumentVersion.id)
                      .join(Document, DocumentVersion.document_id == Document.id).where(
        Document.scope == "campus", Document.status == "active", Document.school_id == effective_school_id(actor),
        IngestionTask.status.in_(("failed", "dead_letter")),
        _not_notified(actor.user_id, "system:admin_failed_task:" + cast(IngestionTask.id, String)),
    ).order_by(IngestionTask.id.desc()).limit(SOURCE_LIMIT - count))
    for ident, version_id, title in rows:
        yield dict(kind="system", dedup_key=f"system:admin_failed_task:{ident}", title="校园资料构建失败",
                   body=title, link_path="/admin/tasks", meta={"task_id": ident, "version_id": version_id})


def materialize(actor: Actor, db: Session) -> int:
    """Single-user lazy sources, at most twenty new candidates per source."""
    prefs = db.scalar(select(UserPreference).where(UserPreference.user_id == actor.user_id))
    sources = [_ddl_candidates(actor, db, prefs), _class_candidates(actor, db, prefs),
               _campus_candidates(actor, db), _admin_candidates(actor, db)]
    inserted = 0
    for source in sources:
        attempted = 0
        for candidate in source:
            inserted += int(insert_notification(db, actor.user_id, **candidate))
            attempted += 1
            if attempted >= SOURCE_LIMIT:
                break
    return inserted


def unread_counts(actor: Actor, db: Session) -> dict:
    counts = dict.fromkeys(KINDS, 0)
    counts.update(dict(db.execute(select(UserNotification.kind, func.count()).where(
        UserNotification.user_id == actor.user_id, UserNotification.is_read.is_(False),
    ).group_by(UserNotification.kind)).all()))
    return {"unread_count": sum(counts.values()), "by_kind": counts}


def notification_view(row: UserNotification) -> dict:
    try:
        meta = json.loads(row.meta_json)
        if not isinstance(meta, dict):
            meta = {}
    except (TypeError, ValueError):
        meta = {}
    return dict(id=row.id, kind=row.kind, title=row.title, body=row.body, link_path=row.link_path,
                meta=meta, is_read=row.is_read, read_at=iso(row.read_at), created_at=iso(row.created_at))


def list_notifications(actor: Actor, db: Session, cursor: int | None, limit: int,
                       kind: str | None, unread_only: bool) -> dict:
    limit = min(limit, 50)
    stmt = select(UserNotification).where(UserNotification.user_id == actor.user_id)
    if cursor is not None:
        stmt = stmt.where(UserNotification.id < cursor)
    if kind is not None:
        stmt = stmt.where(UserNotification.kind == kind)
    if unread_only:
        stmt = stmt.where(UserNotification.is_read.is_(False))
    rows = db.scalars(stmt.order_by(UserNotification.id.desc()).limit(limit + 1)).all()
    has_more = len(rows) > limit
    items = rows[:limit]
    return dict(items=[notification_view(row) for row in items], unread_count=unread_counts(actor, db)["unread_count"],
                next_cursor=items[-1].id if has_more else None, has_more=has_more)


def mark_read(actor: Actor, db: Session, ident: int) -> dict:
    row = db.scalar(select(UserNotification.id).where(UserNotification.id == ident,
                                                      UserNotification.user_id == actor.user_id))
    if row is None:
        raise not_found()
    result = db.execute(update(UserNotification).where(UserNotification.id == ident,
        UserNotification.user_id == actor.user_id, UserNotification.is_read.is_(False)).values(
            is_read=True, read_at=as_utc(clock.now()).replace(tzinfo=None)))
    if result.rowcount:
        db.commit()
    return dict(ok=True, id=ident, unread_count=unread_counts(actor, db)["unread_count"])


def mark_all_read(actor: Actor, db: Session, kind: str | None) -> dict:
    stmt = update(UserNotification).where(UserNotification.user_id == actor.user_id,
                                          UserNotification.is_read.is_(False))
    if kind is not None:
        stmt = stmt.where(UserNotification.kind == kind)
    result = db.execute(stmt.values(is_read=True, read_at=as_utc(clock.now()).replace(tzinfo=None)))
    if result.rowcount:
        db.commit()
    return dict(ok=True, updated=result.rowcount, unread_count=unread_counts(actor, db)["unread_count"])
