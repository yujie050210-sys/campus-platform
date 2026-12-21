"""Offline sync v5: one transaction per push and composite pull cursors.

The preference row is the durable per-user sequence allocator. Operation logs
contain only replay metadata; business snapshots exist only in responses.
"""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone

from fastapi import APIRouter, Body, Depends
from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError
from sqlalchemy import and_, delete, literal, or_, select, union_all, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.auth.service import Actor, require_student
from app.core import db_locks
from app.core.clock import clock, iso
from app.core.db import get_db
from app.core.errors import AppError, conflict
from app.db.models import (DailyCheckin, FocusInterval, FocusSession, StudyPlan,
                           StudyTask, SyncOpLog, TaskEvent, UserPreference, PersonalWikiPage, utcnow)
from app.settings.routes import PREFERENCE_FIELDS, PreferencesPatch
from app.study import service

router = APIRouter(prefix="/sync", tags=["sync"])
MODELS = {"study_plan": StudyPlan, "study_task": StudyTask, "focus_session": FocusSession,
          "daily_checkin": DailyCheckin, "user_preference": UserPreference, "personal_wiki_page": PersonalWikiPage}
FIELDS = {
    "study_plan": {"title", "goal", "start_date", "end_date", "daily_minutes", "status"},
    "study_task": {"title", "scheduled_date", "planned_start_time", "estimated_minutes", "priority",
                   "status", "kind", "due_at", "plan_client_uuid", "completed_local_date"},
    "focus_session": {"task_client_uuid", "status", "target_minutes", "started_at", "ended_at",
                      "last_resumed_at", "accumulated_seconds", "intervals"},
    "daily_checkin": {"local_date", "note", "share_note"},
    "user_preference": set(PREFERENCE_FIELDS),
    "personal_wiki_page": {"slug", "title", "category", "body_md", "backlinks_json"},
}


def _reject(code: str = "VALIDATION_ERROR") -> None:
    raise AppError(code, "同步操作未通过校验", 422)


def _timestamp(value) -> datetime:
    if not isinstance(value, str):
        _reject()
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            _reject()
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError):
        _reject()


def _day(value) -> date:
    if not isinstance(value, str):
        _reject()
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            _reject()
        return parsed
    except ValueError:
        _reject()


def _text(value, minimum: int, maximum: int) -> str:
    if not isinstance(value, str) or not minimum <= len(value) <= maximum:
        _reject()
    if minimum and not value.strip():
        _reject()
    return value


def _integer(value, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        _reject()
    return value


def _payload(entity: str, raw) -> dict:
    if not isinstance(raw, dict):
        _reject()
    if raw.keys() - FIELDS[entity]:
        _reject("PAYLOAD_FIELD_FORBIDDEN")
    p = dict(raw)
    if entity == "personal_wiki_page":
        from app.wiki.service import validate_fields
        return validate_fields(p)
    if entity == "user_preference":
        # PreferencesPatch owns the HTTP contract; sync additionally refuses
        # coercible non-boolean values for the boolean columns.
        for key in ("auto_start_break", "sound_enabled", "conflict_alert_enabled", "notify_ddl_enabled"):
            if key in p and type(p[key]) is not bool:
                _reject()
        try:
            return PreferencesPatch.model_validate(p).model_dump(exclude_unset=True)
        except (ValidationError, TypeError, ValueError):
            _reject()
    for name in ("title", "goal", "note"):
        if name in p:
            maximum = {"title": 120 if entity == "study_plan" else 160, "goal": 2000, "note": 1000}[name]
            p[name] = _text(p[name], 1 if name == "title" else 0, maximum)
    for name in ("start_date", "end_date", "scheduled_date", "local_date", "completed_local_date"):
        if name in p:
            if name == "completed_local_date" and p[name] is None:
                continue
            p[name] = _day(p[name])
            if name in {"local_date", "completed_local_date"} and p[name] > clock.local_date():
                _reject()
    for name in ("started_at", "ended_at", "due_at", "last_resumed_at"):
        if name in p:
            if name != "started_at" and p[name] is None:
                continue
            p[name] = _timestamp(p[name])
    ranges = {"daily_minutes": (10, 600), "estimated_minutes": (5, 480), "accumulated_seconds": (0, 86400)}
    for name, bounds in ranges.items():
        if name in p:
            _integer(p[name], *bounds)
    if "target_minutes" in p and (type(p["target_minutes"]) is not int or not 1 <= p["target_minutes"] <= 180):
        _reject()
    if "share_note" in p and type(p["share_note"]) is not bool:
        _reject()
    enums = {"priority": {"low", "normal", "high"}, "kind": {"task", "deadline"}}
    enums["status"] = {"study_plan": {"active", "archived"}, "study_task": {"todo", "done", "archived"},
                       "focus_session": {"running", "paused", "completed", "cancelled"}, "daily_checkin": set()}[entity]
    for name, options in enums.items():
        if name in p and (not isinstance(p[name], str) or p[name] not in options):
            _reject()
    for name in ("plan_client_uuid", "task_client_uuid"):
        if name in p and p[name] is not None:
            _text(p[name], 1, 36)
    if "planned_start_time" in p and p["planned_start_time"] is not None:
        try:
            p["planned_start_time"] = service._parse_time(p["planned_start_time"])
        except AppError:
            _reject()
    if "intervals" in p:
        intervals = p["intervals"]
        if not isinstance(intervals, list) or len(intervals) > 64:
            _reject()
        normalized = []
        for item in intervals:
            if not isinstance(item, dict) or set(item) != {"start_at", "end_at"}:
                _reject()
            start, end = _timestamp(item["start_at"]), _timestamp(item["end_at"])
            if end < start:
                _reject()
            normalized.append({"start_at": start, "end_at": end})
        p["intervals"] = normalized
    if entity == "daily_checkin":
        p["share_note"] = False
    return p


def _owner(model):
    return model.user_id if model in (UserPreference, DailyCheckin) else model.owner_id


def _find(db: Session, entity: str, user_id: int, client_uuid: str):
    model = MODELS[entity]
    stmt = select(model).where(_owner(model) == user_id)
    if model is not UserPreference:
        stmt = stmt.where(model.client_uuid == client_uuid)
    return db.scalar(stmt.execution_options(populate_existing=True))


def _reference(db: Session, model, user_id: int, client_uuid):
    if client_uuid is None:
        return None
    return db.scalar(select(model).where(model.owner_id == user_id, model.client_uuid == client_uuid))


def _snapshot(db: Session, entity: str, row) -> dict:
    if entity == "personal_wiki_page":
        names = ("slug", "title", "category", "body_md", "backlinks_json", "status", "has_user_edits",
                 "delete_reason", "created_at", "updated_at")
    elif entity == "study_plan":
        names = ("title", "goal", "start_date", "end_date", "daily_minutes", "status", "created_at", "updated_at")
    elif entity == "study_task":
        names = ("title", "scheduled_date", "planned_start_time", "estimated_minutes", "priority", "status",
                 "kind", "due_at", "plan_id", "completed_at", "created_at", "updated_at")
    elif entity == "focus_session":
        names = ("task_id", "status", "target_minutes", "started_at", "ended_at", "accumulated_seconds", "last_resumed_at", "created_at")
    elif entity == "daily_checkin":
        names = ("local_date", "note", "share_note", "created_at")
    else:
        names = PREFERENCE_FIELDS
    payload = {name: getattr(row, name) for name in names}
    if entity == "daily_checkin":
        payload["share_note"] = False
    if entity == "personal_wiki_page":
        payload["has_pending_candidate"] = row.compiled_candidate_md is not None
        payload["backlinks_json"] = json.loads(row.backlinks_json)
    for name, value in list(payload.items()):
        if isinstance(value, datetime):
            payload[name] = iso(value)
        elif isinstance(value, (date, time)):
            payload[name] = value.isoformat()
    if entity == "user_preference":
        payload["custom_period_times_json"] = json.loads(row.custom_period_times_json)
    if entity == "focus_session":
        payload["intervals"] = [{"start_at": iso(i.start_at), "end_at": iso(i.end_at)} for i in db.scalars(
            select(FocusInterval).where(FocusInterval.session_id == row.id).order_by(FocusInterval.id))]
    deleted_at = getattr(row, "deleted_at", None)
    result = {"entity": entity, "client_uuid": getattr(row, "client_uuid", None), "server_id": row.id,
              "version": getattr(row, "version", None), "sync_seq": row.sync_seq,
              "deleted": deleted_at is not None, "payload": payload}
    if deleted_at is not None:
        result["deleted_at"] = iso(deleted_at)
    return result


def _result(op: dict, status: str, row=None, **extra) -> dict:
    result = {"op_id": op["op_id"], "entity": op["entity"], "client_uuid": op["client_uuid"], "status": status, **extra}
    if row is not None:
        result.update(server_id=row.id, server_version=getattr(row, "version", None), sync_seq=row.sync_seq)
    return result


def _completion(p: dict, client_time: datetime | None, now: datetime):
    day = p.get("completed_local_date")
    if day is None:
        day = min(clock.local_date(client_time), clock.local_date()) if client_time is not None else clock.local_date()
    return min(client_time, now) if client_time is not None else now, day


def _task_patch(p: dict) -> dict:
    values = {k: v for k, v in p.items() if k != "completed_local_date"}
    if isinstance(values.get("planned_start_time"), time):
        values["planned_start_time"] = values["planned_start_time"].isoformat()
    return values


def _apply_task(actor: Actor, db: Session, row: StudyTask, p: dict, client_time, now):
    service._guard_plan_active(db, row)
    patch = _task_patch(p)
    status = patch.get("status", row.status)
    version = row.version
    transition = False
    if row.status != "done" and status == "done":
        completed_at, event_day = _completion(p, client_time, now)
        service.complete_task(actor, db, row.id, expected_version=version,
                              completed_at=completed_at, event_local_date=event_day)
        transition = True
    elif row.status == "done" and status == "todo":
        service.reopen_task(actor, db, row.id, expected_version=version)
        transition = True
    else:
        # An accepted empty PATCH still advances this entity once.
        patch.setdefault("title", row.title)
        service.update_task(actor, db, row.id, {**patch, "expected_version": version})
    if transition:
        values = {k: v for k, v in p.items() if k not in {"status", "completed_local_date"}}
        if "title" in values:
            values["title"] = values["title"].strip()
        if values:
            # Completion/reopen already allocated the one version and sequence.
            db.execute(update(StudyTask).where(StudyTask.id == row.id, StudyTask.owner_id == actor.user_id)
                       .values(**values))
    db.flush()
    db.refresh(row)


def _canonical_focus(db: Session, actor: Actor, row: FocusSession | None, p: dict, now: datetime) -> dict:
    """Validate the effective ledger before allocating a version or sequence."""
    target = {name: p.get(name, getattr(row, name) if row else default) for name, default in (
        ("target_minutes", 25), ("status", "running"), ("started_at", None),
        ("ended_at", None), ("accumulated_seconds", 0))}
    minutes, accumulated = target["target_minutes"], target["accumulated_seconds"]
    _integer(minutes, 1, 180)
    _integer(accumulated, 0, minutes * 60)
    started, ended = target["started_at"], target["ended_at"]
    latest = now + timedelta(seconds=60)
    if started is None or started > latest or (ended is not None and (ended > latest or ended < started)):
        _reject()
    existing = [] if row is None else [(iv.start_at, iv.end_at) for iv in db.scalars(
        select(FocusInterval).where(FocusInterval.session_id == row.id)
        .order_by(FocusInterval.start_at, FocusInterval.end_at, FocusInterval.id)) if iv.end_at > iv.start_at]
    incoming, placeholders = [], []
    for iv in p.get("intervals", []):
        a, b = iv["start_at"], iv["end_at"]
        if a > latest or b > latest:
            _reject()
        if b == a:
            placeholders.append(a)
        else:
            original = next(((x, y) for x, y in existing if abs((a-x).total_seconds()) < .001
                             and abs((b-y).total_seconds()) < .001), None)
            incoming.append(original or (a, b))
    incoming.sort()
    if row is None and placeholders and not incoming and "status" not in p and not p.get("last_resumed_at"):
        # Legacy validation rejects an untyped zero-only ledger. An explicit
        # running state/start establishes an open segment; an omitted ledger
        # retains the existing server-generated placeholder fallback.
        _reject()
    if incoming:
        prefix = [iv for iv in existing if iv[1] <= incoming[0][0]]
        suffix = [iv for iv in existing if iv[0] >= incoming[-1][1]]
        if existing and not prefix and not suffix and (incoming[0][0] > existing[0][0] or incoming[-1][1] < existing[-1][1]):
            _reject()
        closed = sorted(prefix + incoming + suffix)
    else:
        closed = list(existing)
    status = target["status"]
    if not closed and accumulated and status in {"completed", "cancelled"} and "intervals" not in p:
        if ended is None or ended <= started or accumulated > int((ended-started).total_seconds()):
            _reject()
        closed = [(started, started + timedelta(seconds=accumulated))]
    for index, (a, b) in enumerate(closed):
        if a > latest or b > latest or (index and closed[index-1][1] > a):
            _reject()
    floor_sum = sum(int((b-a).total_seconds()) for a, b in closed)
    historical_stale = bool(row and sum(int((b-a).total_seconds()) for a, b in existing) > row.target_minutes * 60)
    unchanged_stale = bool(historical_stale and closed == existing and accumulated == row.accumulated_seconds)
    if historical_stale and not unchanged_stale:
        _reject()
    if not unchanged_stale and (floor_sum > minutes * 60 or accumulated != floor_sum):
        _reject()
    active_start = None
    if status == "running":
        active_start = p.get("last_resumed_at")
        if active_start is None and placeholders:
            # Only a tail placeholder may describe a current open segment.
            active_start = max(placeholders)
        if active_start is None:
            if row is None:
                active_start = started
            elif row.status == "running":
                active_start = row.last_resumed_at or row.started_at
            else:
                _reject()
        if active_start > latest or active_start < started or (closed and active_start < closed[-1][1]):
            _reject()
    elif p.get("last_resumed_at") is not None:
        _reject()
    for a, b in closed:
        stmt = select(FocusInterval.id).join(FocusSession, FocusSession.id == FocusInterval.session_id).where(
            FocusSession.owner_id == actor.user_id, FocusSession.deleted_at.is_(None),
            FocusInterval.end_at > FocusInterval.start_at,
            FocusInterval.start_at < b, FocusInterval.end_at > a,
        )
        if row is not None:
            stmt = stmt.where(FocusSession.id != row.id)
        if db.scalar(stmt.limit(1)) is not None:
            _reject("FOCUS_INTERVAL_OVERLAP")
    intervals = [{"start_at": a, "end_at": b} for a, b in closed]
    if active_start is not None:
        intervals.append({"start_at": active_start, "end_at": active_start})
    return {**p, **target, "last_resumed_at": active_start, "intervals": intervals}


def _focus_intervals(db: Session, row: FocusSession, p: dict) -> None:
    db.execute(delete(FocusInterval).where(FocusInterval.session_id == row.id))
    db.add_all([FocusInterval(session_id=row.id, owner_id=row.owner_id, **iv) for iv in p["intervals"]])


def _checkin(db: Session, actor: Actor, op: dict, p: dict):
    if "local_date" not in p:
        _reject()
    row = db.scalar(select(DailyCheckin).where(DailyCheckin.user_id == actor.user_id,
                                              DailyCheckin.local_date == p["local_date"]))
    if row is None:
        row = _find(db, "daily_checkin", actor.user_id, op["client_uuid"])
    service._sync_write_guard(db, actor.user_id)
    seq = service._next_sync_seq(db, actor.user_id)[0]
    if row is None:
        row = DailyCheckin(user_id=actor.user_id, client_uuid=op["client_uuid"], sync_seq=seq,
                           local_date=p["local_date"], note=p.get("note", ""), share_note=False)
        db.add(row)
        status = "created"
    else:
        if p.get("note"):
            row.note = p["note"]
        row.share_note = False
        row.client_uuid = row.client_uuid or op["client_uuid"]
        row.sync_seq = seq
        status = "merged"
    db.flush()
    return _result(op, status, row, server_client_uuid=row.client_uuid)


def _delete(db: Session, actor: Actor, op: dict, row):
    if op["entity"] == "personal_wiki_page":
        from app.wiki import service as wiki
        if row is not None and row.delete_reason == "privacy_purge":
            _reject("ENTITY_PURGED")
        if row is None or row.deleted_at is not None:
            return _result(op, "already_deleted", row)
        if "base_version" not in op:
            _reject("BASE_VERSION_REQUIRED")
        if op["base_version"] != row.version:
            return _result(op, "conflict_server_won", row, server_snapshot=_snapshot(db, op["entity"], row))
        wiki.delete_page(db, row)
        return _result(op, "deleted", row)
    if row is None or row.deleted_at is not None:
        return _result(op, "already_deleted", row)
    if "base_version" in op and op["base_version"] != row.version:
        return _result(op, "conflict_server_won", row, server_snapshot=_snapshot(db, op["entity"], row))
    service._sync_write_guard(db, actor.user_id)
    tasks = []
    if op["entity"] == "study_plan":
        tasks = db.scalars(select(StudyTask).where(StudyTask.owner_id == actor.user_id,
                           StudyTask.plan_id == row.id, StudyTask.deleted_at.is_(None)).order_by(StudyTask.id)).all()
    seqs = service._next_sync_seq(db, actor.user_id, 1 + len(tasks))
    now = clock.now().replace(tzinfo=None)
    row.deleted_at, row.sync_seq, row.updated_at = now, seqs[0], now
    row.version += 1
    for task, seq in zip(tasks, seqs[1:]):
        task.plan_id, task.sync_seq, task.updated_at = None, seq, now
        task.version += 1
    db.flush()
    # The batch cursor includes cascade writes, while next_entity/id identify
    # the final successful operation's business entity (not the watermark).
    result = _result(op, "deleted", row)
    result["_write_cursor"] = seqs[-1]
    return result


def _upsert(db: Session, actor: Actor, op: dict, row, p: dict, client_time):
    entity = op["entity"]
    now = clock.now().replace(tzinfo=None)
    if entity == "personal_wiki_page":
        from app.wiki import service as wiki
        if row is not None:
            if row.deleted_at is not None:
                _reject("ENTITY_PURGED" if row.delete_reason == "privacy_purge" else "ENTITY_DELETED")
            if "base_version" not in op:
                _reject("BASE_VERSION_REQUIRED")
            if op["base_version"] != row.version:
                return _result(op, "conflict_server_won", row, server_snapshot=_snapshot(db, entity, row))
            wiki.patch_page(db, row, p, op["base_version"])
            return _result(op, "applied", row)
        if "base_version" in op:
            _reject("ENTITY_NOT_FOUND")
        row = wiki.create_page(db, actor.user_id, p, op["client_uuid"])
        return _result(op, "created", row)
    if entity == "daily_checkin":
        return _checkin(db, actor, op, p)
    if row is not None and getattr(row, "deleted_at", None) is not None:
        _reject("ENTITY_DELETED")
    # Resolve references without soft-delete filters, then validate separately,
    # before allocating or writing any task row.
    if entity == "study_task":
        if "plan_client_uuid" in p:
            plan = _reference(db, StudyPlan, actor.user_id, p.pop("plan_client_uuid"))
            if plan is not None and plan.deleted_at is not None:
                _reject("PLAN_DELETED")
            if plan is not None and plan.status == "archived":
                _reject("PLAN_ARCHIVED")
            p["plan_id"] = plan.id if plan is not None else None
        if row is not None:
            service._guard_plan_active(db, row)
    if entity == "focus_session" and "task_client_uuid" in p:
        task = _reference(db, StudyTask, actor.user_id, p.pop("task_client_uuid"))
        p["task_id"] = task.id if task is not None and task.deleted_at is None else None
    if row is None:
        if "base_version" in op:
            _reject("ENTITY_NOT_FOUND")
        required = {"study_plan": {"title", "start_date", "end_date"}, "study_task": {"title", "scheduled_date"},
                    "focus_session": {"started_at"}, "user_preference": set()}[entity]
        if required - p.keys():
            _reject()
        status = "created"
    else:
        base = op.get("base_version")
        status = "applied"
        if entity == "focus_session":
            if base is None:
                _reject("BASE_VERSION_REQUIRED")
            won = base == row.version
        else:
            if base is None and client_time is None:
                _reject("BASE_VERSION_REQUIRED")
            won = base == row.version
            if not won and client_time is not None:
                won = min(client_time, now + timedelta(minutes=5)) > row.updated_at
                if won:
                    status = "applied_lww"
        if not won:
            return _result(op, "conflict_server_won", row, server_snapshot=_snapshot(db, entity, row))
    if entity == "study_plan":
        start, end = p.get("start_date", row.start_date if row else None), p.get("end_date", row.end_date if row else None)
        if end < start:
            _reject()
    service._sync_write_guard(db, actor.user_id)
    if entity == "focus_session":
        p = _canonical_focus(db, actor, row, p, now)
    if entity == "study_task":
        if row is None:
            service_result = service.create_task(actor, db, _task_patch(p), None)
            row = db.get(StudyTask, service_result["id"])
            row.client_uuid = op["client_uuid"]
            row.kind = p.get("kind", "task")
            row.due_at = p.get("due_at")
            row.status = p.get("status", "todo")
            if row.status == "done":
                row.completed_at, event_day = _completion(p, client_time, now)
                db.add(TaskEvent(task_id=row.id, owner_id=actor.user_id, kind="completed", local_date=event_day))
        else:
            _apply_task(actor, db, row, p, client_time, now)
    elif entity == "study_plan":
        if row is None:
            created = service.create_plan(actor, db, p, None)
            row = db.get(StudyPlan, created["plan"]["id"])
            row.client_uuid = op["client_uuid"]
            row.status = p.get("status", "active")
        else:
            p.setdefault("title", row.title)
            service.update_plan(actor, db, row.id, {**p, "expected_version": row.version})
    elif entity == "user_preference":
        seq = service._next_sync_seq(db, actor.user_id)[0]
        if row is None:
            row = _find(db, entity, actor.user_id, op["client_uuid"])
        else:
            row.version += 1
        for key, value in p.items():
            setattr(row, key, json.dumps(value, ensure_ascii=False) if key == "custom_period_times_json" else value)
        row.sync_seq, row.updated_at = seq, utcnow()
    else:
        seq = service._next_sync_seq(db, actor.user_id)[0]
        fields = {k: v for k, v in p.items() if k != "intervals"}
        if row is None:
            row = FocusSession(owner_id=actor.user_id, client_uuid=op["client_uuid"], sync_seq=seq,
                               version=1, **fields)
            db.add(row)
        else:
            for key, value in fields.items():
                setattr(row, key, value)
            row.version += 1
            row.sync_seq = seq
        db.flush()
        _focus_intervals(db, row, p)
    db.flush()
    return _result(op, status, row)


def _validate_batch(raw):
    if not isinstance(raw, dict) or raw.keys() != {'ops'} or not isinstance(raw.get("ops"), list) or not 1 <= len(raw["ops"]) <= 100:
        _reject()
    for op in raw["ops"]:
        if not isinstance(op, dict):
            _reject()
        if op.keys() - {'op_id', 'entity', 'client_uuid', 'action', 'base_version', 'client_updated_at', 'payload'}:
            _reject('PAYLOAD_FIELD_FORBIDDEN')
        for key in ("op_id", "client_uuid"):
            if not isinstance(op.get(key), str) or not 1 <= len(op[key]) <= 36:
                _reject()
        if not isinstance(op.get("entity"), str) or op["entity"] not in MODELS:
            _reject()
    wiki_bytes = sum(len(json.dumps(op.get("payload"), ensure_ascii=False).encode("utf-8"))
                     for op in raw["ops"] if op["entity"] == "personal_wiki_page")
    if wiki_bytes > 1024 * 1024:
        _reject("WIKI_BATCH_TOO_LARGE")
    return raw["ops"]


@router.post("/push")
def push(raw: object = Body(...), actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    ops = _validate_batch(raw)
    try:
        db_locks.enter_user_write_tx(db, actor.user_id)
        _check_binding(db, actor)
    except OperationalError as exc:
        if db_locks.is_lock_contention(exc):
            raise conflict("该资源正在处理中，请稍后重试", "MUTATION_IN_PROGRESS")
        raise
    results, cursor, last = [], None, None
    try:
        for op in ops:
            log = db.get(SyncOpLog, (actor.user_id, op["op_id"]))
            if log is not None:
                saved = json.loads(log.result_json)
                result = {"op_id": op["op_id"], "entity": log.entity, "client_uuid": log.client_uuid,
                          **saved, "status": "purged" if saved.get("status") == "purged" else "replayed"}
                if "version" in result:
                    result["server_version"] = result.pop("version")
                results.append(result)
                continue
            try:
                with db.begin_nested():
                    action = op.get("action")
                    if action not in ("upsert", "delete") or (action == "delete" and op["entity"] not in ("study_plan", "study_task", "personal_wiki_page")):
                        _reject("ACTION_NOT_ALLOWED")
                    if "base_version" in op and type(op["base_version"]) is not int:
                        _reject()
                    client_time = _timestamp(op["client_updated_at"]) if "client_updated_at" in op else None
                    p = _payload(op["entity"], op.get("payload"))
                    row = _find(db, op["entity"], actor.user_id, op["client_uuid"])
                    result = _delete(db, actor, op, row) if action == "delete" else _upsert(db, actor, op, row, p, client_time)
            except AppError as exc:
                result = _result(op, "rejected", code=exc.code)
            successful = result["status"] in {"created", "applied", "applied_lww", "merged", "deleted"}
            write_cursor = result.pop("_write_cursor", result.get("sync_seq"))
            if successful:
                cursor = max(cursor or 0, write_cursor)
                last = (op["entity"], result["server_id"])
            saved = {key: result[key] for key in ("status", "code", "server_id", "client_uuid", "sync_seq") if key in result}
            if "server_version" in result:
                saved["version"] = result["server_version"]
            db.add(SyncOpLog(user_id=actor.user_id, op_id=op["op_id"], entity=op["entity"],
                             client_uuid=op["client_uuid"], result_json=json.dumps(saved), applied_at=utcnow()))
            db.flush()  # Includes the log, so a same-batch duplicate is visible.
            results.append(result)
        db.commit()
    except Exception:
        db.rollback()
        raise
    response = {"results": results, "cursor": cursor}
    if last is not None:
        response.update(next_entity=last[0], next_id=last[1])
    return response


@router.get("/pull")
def pull(cursor: int = -1, cursor_entity: str | None = None, cursor_id: int | None = None,
         limit: int = 200, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    db_locks.enter_user_write_tx(db, actor.user_id)
    _check_binding(db, actor)
    if cursor < -1:
        _reject()
    if (cursor_entity is None) != (cursor_id is None):
        _reject("INCOMPLETE_CURSOR")
    limit = max(1, min(500, limit))
    selects = []
    for entity, model in MODELS.items():
        selects.append(select(model.sync_seq.label("seq"), literal(entity).label("entity"), model.id.label("id"))
                       .where(_owner(model) == actor.user_id))
    combined = union_all(*selects).subquery()
    condition = combined.c.seq > cursor
    if cursor_entity is not None:
        condition = or_(condition, and_(combined.c.seq == cursor,
                        or_(combined.c.entity > cursor_entity,
                            and_(combined.c.entity == cursor_entity, combined.c.id > cursor_id))))
    keys = db.execute(select(combined).where(condition).order_by(combined.c.seq, combined.c.entity, combined.c.id)
                      .limit(limit + 1)).all()
    items = [_snapshot(db, key.entity, db.get(MODELS[key.entity], key.id)) for key in keys[:limit]]
    response = {"items": items, "next_cursor": keys[min(len(keys), limit) - 1].seq if items else cursor,
                "has_more": len(keys) > limit}
    if items:
        response.update(next_entity=items[-1]["entity"], next_id=items[-1]["server_id"])
    return jsonable_encoder(response)


def _check_binding(db, actor):
    from app.db.models import User
    if 'trusted_binding' in db.info:
        from app.auth.workspace import verify_binding
        verify_binding(db, db.info['trusted_binding'])
    user = db.get(User, actor.user_id, populate_existing=True)
    if (user is None or user.status != 'active' or user.school_id != actor.school_id
            or user.workspace_id != actor.workspace_id or user.workspace_generation != actor.generation):
        raise AppError('WORKSPACE_STALE', '工作区已变化', 409)
