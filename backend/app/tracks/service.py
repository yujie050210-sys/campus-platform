"""Track projections, deterministic replacements and personal progress."""
from __future__ import annotations

import json
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.clock import clock
from app.core.errors import AppError
from app.core.idempotency import _ensure_outer_transaction
from app.db.models import DailyCheckin, StudyTask, TaskEvent, TrackSchoolRule, TrackTarget
from app.knowledge.sources import build_source_ref, unlinked_source_ref
from app.study.checkins import get_streak

TARGET_KINDS = ("kaoyan", "competition", "cert")


def school_item(row, source_ref):
    status, reason, line, ratio = "unknown", None, None, None
    if source_ref is None:
        reason = "source_missing"
        source_ref = unlinked_source_ref()
    elif source_ref["scope"] != "campus":
        reason = "source_blocked"
        source_ref = unlinked_source_ref()
    elif source_ref["usable"] is False:
        reason = "source_blocked"
    else:
        line = row.retest_line
        ratio = row.admission_ratio if row.admission_ratio and row.admission_ratio.strip() else None
        if line is None or ratio is None:
            reason = "field_unpublished"
        else:
            status = "known"
    return {
        "id": row.id, "school_name": row.school_name, "major_name": row.major_name,
        "exam_subject": row.exam_subject, "retest_line": line, "admission_ratio": ratio,
        "status": status, "reason_code": reason, "source_ref": source_ref,
    }


def list_schools(actor, db):
    items = []
    for row in db.scalars(select(TrackSchoolRule).order_by(TrackSchoolRule.id)).all():
        try:
            source_ref = build_source_ref(actor, db, "knowledge_version", row.source_version_id)
        except AppError as exc:
            if exc.code != "NOT_FOUND":
                raise
            source_ref = None
        items.append(school_item(row, source_ref))
    return {"items": items}


def replace_school_rules(db, drafts):
    rows = db.scalars(select(TrackSchoolRule).order_by(TrackSchoolRule.id)).all()
    groups = {}
    for row in rows:
        groups.setdefault((row.school_name.strip(), row.major_name.strip()), []).append(row)
    now = clock.now().replace(tzinfo=None)
    for draft in drafts:
        pair = (draft["school_name"], draft["major_name"])
        previous = groups.pop(pair, [])
        if previous:
            current = previous[0]
            for field, value in draft.items():
                setattr(current, field, value)
            current.updated_at = now
            for duplicate in previous[1:]:
                db.delete(duplicate)
        else:
            db.add(TrackSchoolRule(**draft, updated_at=now))
    for previous in groups.values():
        for row in previous:
            db.delete(row)
    db.flush()


def _safe_target(raw):
    try:
        target = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return {}
    if not isinstance(target, dict):
        return {}
    try:
        json.dumps(target, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, UnicodeEncodeError, RecursionError):
        return {}
    return target


def list_targets(actor, db):
    result = {kind: {} for kind in TARGET_KINDS}
    rows = db.scalars(select(TrackTarget).where(TrackTarget.user_id == actor.user_id)).all()
    for row in rows:
        if row.track_kind in result:
            result[row.track_kind] = _safe_target(row.target_json)
    return result


def put_target(actor, db, kind, compact):
    now = clock.now().replace(tzinfo=None)
    query = select(TrackTarget).where(TrackTarget.user_id == actor.user_id, TrackTarget.track_kind == kind)
    row = db.scalar(query)
    if row is not None:
        row.target_json = compact
        row.updated_at = now
        db.flush()
    else:
        record = TrackTarget(user_id=actor.user_id, track_kind=kind, target_json=compact, created_at=now, updated_at=now)
        _ensure_outer_transaction(db)
        try:
            with db.begin_nested():
                db.add(record)
                db.flush()
        except IntegrityError:
            row = db.scalar(query)
            if row is None:
                raise
            row.target_json = compact
            row.updated_at = now
            db.flush()
        else:
            row = record
    return row


def overview(actor, db, today):
    statuses = db.scalars(select(StudyTask.status).where(
        StudyTask.owner_id == actor.user_id, StudyTask.deleted_at.is_(None), StudyTask.status.in_(("todo", "done")),
    )).all()
    done = statuses.count("done")
    total = len(statuses)
    days = [today - timedelta(days=offset) for offset in range(6, -1, -1)]
    task_rows = db.scalars(select(TaskEvent).where(
        TaskEvent.owner_id == actor.user_id, TaskEvent.kind == "completed",
        TaskEvent.local_date >= days[0], TaskEvent.local_date <= days[-1],
    )).all()
    tasks_by_day = {}
    for event in task_rows:
        tasks_by_day[event.local_date] = tasks_by_day.get(event.local_date, 0) + 1
    checkin_days = set(db.scalars(select(DailyCheckin.local_date).where(
        DailyCheckin.user_id == actor.user_id,
        DailyCheckin.local_date >= days[0], DailyCheckin.local_date <= days[-1],
    )).all())
    return {
        "done": done, "total": total, "progress": round(done * 100 / total) if total else 0,
        "heat": [min(3, (1 if day in checkin_days else 0) + tasks_by_day.get(day, 0)) for day in days],
        "streak": get_streak(actor, db, today=today),
    }
