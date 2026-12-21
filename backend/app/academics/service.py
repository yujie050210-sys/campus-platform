"""B08-B1 学业导入 preview/commit 业务。

关键顺序（冻结 §3.0/§4.2.2）：``claim`` 先取得真实写事务，随后在同一事务内读
``MAX(result_revision)``、比较 ``expected_revision``、写事实表、写批次状态、写审计，
最后 ``finish``。锁错误在 claim 内由幂等模块判定；claim 之后的锁错误回滚后重读 MAX，
映射为 ``REVISION_CONFLICT`` 或有界重试 ``IMPORT_RETRY_LATER``，绝不冒 500 或冒充回放。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.academics import schemas
from app.auth.service import effective_school_id
from app.core import db_locks, idempotency
from app.core.clock import clock, iso
from app.core.errors import AppError, conflict
from app.db.models import (
    AcademicBellSchedule,
    AcademicCalendarEvent,
    AcademicImportAudit,
    AcademicImportBatch,
    AcademicImportRecord,
    AcademicTermCalendar,
    CourseMeeting,
    GradeAttempt,
    UserPreference,
)

PREVIEW_TTL_SECONDS = 1800
COMMIT_ACTION = "academic.import.commit"


def read_current_calendar(actor: Any, db: Session, term: str | None = None) -> dict[str, Any]:
    """Read an actor-visible calendar without creating preferences or writing."""
    today = clock.local_date()
    candidate = term
    if candidate is None:
        candidate = db.scalar(select(UserPreference.current_term).where(UserPreference.user_id == actor.user_id)) or None
    school_id = effective_school_id(actor)
    stmt = select(AcademicTermCalendar).where(
        (AcademicTermCalendar.school_id == school_id) | AcademicTermCalendar.school_id.is_(None)
    ).order_by(AcademicTermCalendar.school_id.is_(None),
               AcademicTermCalendar.start_date.desc(), AcademicTermCalendar.id.desc())
    if candidate is not None:
        row = db.scalar(stmt.where(AcademicTermCalendar.term == candidate))
    else:
        rows = db.scalars(stmt).all()
        row = next((r for r in rows if r.start_date <= today < r.start_date + timedelta(weeks=r.total_weeks)),
                   rows[0] if rows else None)
    result = dict(term=candidate, today=today.isoformat(), weekday=today.isoweekday(),
                  term_start_date=None, total_weeks=None, current_week=None, status="unconfigured", source="none")
    if row is None:
        return result
    days = (today - row.start_date).days
    status = "before_term" if days < 0 else "in_term" if days < row.total_weeks * 7 else "after_term"
    result.update(term=row.term, term_start_date=row.start_date.isoformat(), total_weeks=row.total_weeks,
                  current_week=days // 7 + 1 if status == "in_term" else None,
                  status=status, source="academic_calendar")
    return result


def read_timetable(actor: Any, db: Session, term: str, campus: str | None = None) -> dict[str, Any]:
    """只投影本人的学期事实；superseded 来源批次不影响仍有效的课。"""
    today = clock.local_date()
    rows = db.execute(
        select(
            CourseMeeting.weekday, CourseMeeting.section_start,
            CourseMeeting.section_end, CourseMeeting.course_name,
            CourseMeeting.teacher, CourseMeeting.location, CourseMeeting.weeks_csv,
            CourseMeeting.campus,
        )
        .where(CourseMeeting.user_id == actor.user_id, CourseMeeting.term == term)
        .order_by(
            CourseMeeting.weekday, CourseMeeting.section_start,
            CourseMeeting.section_end, CourseMeeting.course_name,
        )
    ).mappings().all()
    meetings = []
    for row in rows:
        try:
            weeks = [int(value) for value in row["weeks_csv"].split(",")]
            if not weeks or any(not 1 <= value <= 30 for value in weeks):
                raise ValueError("weeks out of range")
        except (AttributeError, TypeError, ValueError) as exc:
            raise AppError(
                "VALIDATION_ERROR", "weeks_csv 无法解析", 422, {"field": "weeks_csv"}
            ) from exc
        meetings.append({**row, "weeks": weeks})
    calendar = db.scalar(select(AcademicTermCalendar).where(AcademicTermCalendar.term == term))
    current_week = None
    off_days = []
    if calendar is not None:
        end_date = calendar.start_date + timedelta(weeks=calendar.total_weeks)
        if calendar.start_date <= today < end_date:
            current_week = (today - calendar.start_date).days // 7 + 1
        events = db.scalars(
            select(AcademicCalendarEvent)
            .where(AcademicCalendarEvent.term == term)
            .order_by(AcademicCalendarEvent.event_date)
        ).all()
        off_days = [
            {"date": event.event_date.isoformat(), "weekday": event.event_date.isoweekday(),
             "kind": event.kind, "label": event.label}
            for event in events
        ]
    effective_campus = campus or "default"
    sections = read_bell_schedule(db, effective_campus)
    if not sections and effective_campus != "default":
        effective_campus = "default"
        sections = read_bell_schedule(db, effective_campus)
    return {
        "term": term, "today": today.isoformat(), "weekday": today.isoweekday(),
        "term_start_date": calendar.start_date.isoformat() if calendar is not None else None,
        "total_weeks": calendar.total_weeks if calendar is not None else None,
        "current_week": current_week, "campus": effective_campus,
        "sections": sections, "off_days": off_days, "meetings": meetings,
    }


def read_bell_schedule(db: Session, campus: str) -> list[dict[str, Any]]:
    rows = db.execute(
        select(AcademicBellSchedule.section_no, AcademicBellSchedule.start_time,
               AcademicBellSchedule.end_time)
        .where(AcademicBellSchedule.campus == campus)
        .order_by(AcademicBellSchedule.section_no)
    ).mappings().all()
    return [dict(row) for row in rows]


def replace_term_calendar(db: Session, term: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Replace a complete term in the caller's single commit/rollback boundary."""
    now = _now_naive()
    db.execute(delete(AcademicCalendarEvent).where(AcademicCalendarEvent.term == term))
    row = db.scalar(select(AcademicTermCalendar).where(AcademicTermCalendar.term == term))
    if row is None:
        db.add(AcademicTermCalendar(
            term=term, start_date=payload["start_date"], total_weeks=payload["total_weeks"],
            created_at=now, updated_at=now,
        ))
    else:
        row.start_date = payload["start_date"]
        row.total_weeks = payload["total_weeks"]
        row.updated_at = now
    db.add_all([
        AcademicCalendarEvent(
            term=term, event_date=event["date"], kind=event["kind"], label=event["label"],
            created_at=now, updated_at=now,
        )
        for event in payload["events"]
    ])
    return {"term": term, "start_date": payload["start_date"].isoformat(),
            "total_weeks": payload["total_weeks"], "events": len(payload["events"])}


def replace_bell_schedule(db: Session, campus: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Replace one campus; an empty list clears its configuration."""
    now = _now_naive()
    db.execute(delete(AcademicBellSchedule).where(AcademicBellSchedule.campus == campus))
    db.add_all([
        AcademicBellSchedule(campus=campus, **section, created_at=now, updated_at=now)
        for section in payload["sections"]
    ])
    return {"campus": campus, "sections": len(payload["sections"])}


def _now_naive() -> datetime:
    return clock.now().replace(tzinfo=None)


def _record_count(records: list[tuple[dict[str, Any], str, str]]) -> int:
    return len(records)


def _domain_max_revision(db: Session, user_id: int, kind: str, term: str) -> int:
    value = db.scalar(
        select(func.max(AcademicImportBatch.result_revision)).where(
            AcademicImportBatch.user_id == user_id,
            AcademicImportBatch.kind == kind,
            AcademicImportBatch.term == term,
            AcademicImportBatch.status == "committed",
        )
    )
    maximum = int(value or 0)
    if kind == "grades" and term != "__multi__":
        # A total transcript also mutates each real term. Keep its revision
        # visible after a later multi batch supersedes its batch status.
        batches = db.execute(select(AcademicImportBatch.id, AcademicImportBatch.result_revision).where(
            AcademicImportBatch.user_id == user_id, AcademicImportBatch.kind == "grades",
            AcademicImportBatch.term == "__multi__", AcademicImportBatch.status.in_(("committed", "superseded")),
            AcademicImportBatch.result_revision.is_not(None),
        )).all()
        for batch_id, revision in batches:
            if term in _batch_terms(db, batch_id):
                maximum = max(maximum, revision)
    return maximum


def _batch_terms(db: Session, batch_id: int) -> list[str]:
    return sorted({dto["term"] for dto, _, _ in _load_records(db, batch_id)})


def _revision_for_terms(db: Session, user_id: int, kind: str, term: str, terms: list[str]) -> int:
    domains = sorted(set(terms) | {"__multi__"}) if term == "__multi__" else [term]
    return sum(_domain_max_revision(db, user_id, kind, target) for target in domains)


def _expire_stale_previews(db: Session, user_id: int, now: datetime) -> None:
    db.execute(
        update(AcademicImportBatch)
        .where(
            AcademicImportBatch.user_id == user_id,
            AcademicImportBatch.status == "previewed",
            AcademicImportBatch.expires_at <= now,
        )
        .values(status="expired")
    )


def _audit(
    db: Session,
    *,
    user_id: int,
    batch_id: int | None,
    action: str,
    reason_code: str | None,
    record_count: int,
    now: datetime,
) -> None:
    db.add(
        AcademicImportAudit(
            user_id=user_id,
            batch_id=batch_id,
            action=action,
            reason_code=reason_code,
            record_count=record_count,
            created_at=now,
        )
    )


def _preview_impact(db: Session, user_id: int, kind: str, terms: list[str],
                    scope: str, keys: set[str]) -> str | None:
    """Mirror the commit matching rules without loading entire historical records."""
    if kind == "schedule":
        rows = db.execute(select(CourseMeeting.term, CourseMeeting.course_name,
                                 CourseMeeting.weekday, CourseMeeting.section_start, CourseMeeting.weeks_csv)
                          .where(CourseMeeting.user_id == user_id, CourseMeeting.term.in_(terms)))
        existing = {schemas.make_record_key(kind, {**r, "weeks": r["weeks_csv"].split(",")})
                    for r in rows.mappings()}
    else:
        rows = db.execute(select(GradeAttempt.term, GradeAttempt.course_name, GradeAttempt.attempt_key)
                          .where(GradeAttempt.user_id == user_id, GradeAttempt.term.in_(terms)))
        existing = {schemas.make_record_key(kind, dict(r)) for r in rows.mappings()}
    if not existing:
        return None
    if scope == "full":
        return f"将整批替换已有的 {len(existing)} 条记录，其中 {len(existing - keys)} 条未出现在本次导入中。"
    repeated = len(keys & existing)
    if repeated:
        return f"与已有记录重复 {repeated} 条，将更新这些记录，另新增 {len(keys) - repeated} 条。"
    return None


def create_preview(
    actor: Any,
    db: Session,
    *,
    envelope: dict[str, Any],
    raw_records: list[tuple[dict[str, Any], str]],
    warnings: list[str] | None = None,
    source_file_sha256: str | None = None,
    source_file_name: str | None = None,
) -> dict[str, Any]:
    now = _now_naive()
    _expire_stale_previews(db, actor.user_id, now)

    replaces_id = envelope.get("replaces_batch_id")
    if replaces_id is not None:
        old = db.get(AcademicImportBatch, replaces_id)
        if old is None or old.user_id != actor.user_id:
            raise AppError("BATCH_NOT_FOUND", "该导入批次不存在或已不可访问", 404)
        if old.status != "previewed":
            raise conflict("该批次已不可编辑", "BATCH_NOT_EDITABLE")

    kind = envelope["kind"]
    term = envelope["term"]
    flexible = envelope["source_profile"] == schemas.FLEXIBLE_SOURCE_PROFILE
    warnings = list(warnings or [])
    canonical: list[tuple[dict[str, Any], str, str]] = []
    seen: dict[str, str] = {}
    grade_rows: dict[str, str] = {}
    for raw, row_ref in raw_records:
        row_term = raw.get("term", term) if flexible and kind == "grades" and isinstance(raw, dict) else term
        try:
            dto = schemas.normalize_record(kind, raw, row_term)
        except AppError as exc:
            if flexible:
                exc.detail.setdefault("row", row_ref)
            raise
        key = schemas.make_record_key(kind, dto)
        if flexible and kind == "grades":
            fingerprint = schemas.dto_json(dto)
            if fingerprint in grade_rows:
                raise AppError("DUPLICATE_RECORD_KEY", "存在完全重复的成绩，请删除重复行或注明考核性质。", 422,
                               {"row": row_ref, "first_row": grade_rows[fingerprint]})
            grade_rows[fingerprint] = row_ref
        if flexible and kind == "grades" and key in seen:
            original = dto["attempt_key"]
            index = 2
            while key in seen:
                dto["attempt_key"] = f"{original[:48]}_attempt_{index}"
                key = schemas.make_record_key(kind, dto)
                index += 1
            warnings.append(f"{row_ref} 与已有行的课程及考核性质重复，已按多次考核区分，请核对。")
        if key in seen:
            message = ("课程名称、星期、起始节次与周次重复，请只保留一条。"
                       if kind == "schedule" else "课程名称和考核标识重复，请核对成绩。")
            raise AppError("DUPLICATE_RECORD_KEY", message, 422, {"row": row_ref, "first_row": seen[key]})
        seen[key] = row_ref
        canonical.append((dto, key, row_ref))
    if not canonical:
        raise AppError("NO_DATA_ROWS", "没有可导入的数据行", 422)

    terms = sorted({dto["term"] for dto, _, _ in canonical})
    if flexible and kind == "grades":
        if len(terms) > 32:
            raise AppError("VALIDATION_ERROR", "单批不得超过 32 学期", 422)
        if envelope.get("confirmed_terms") is not None and sorted(set(envelope["confirmed_terms"])) != terms:
            raise AppError("VALIDATION_ERROR", "confirmed_terms 与实际学期不一致", 422)
        term = terms[0] if len(terms) == 1 else "__multi__"
    base_revision = _revision_for_terms(db, actor.user_id, kind, term, terms)
    impact = _preview_impact(db, actor.user_id, kind, terms, envelope["scope"], set(seen))
    if impact:
        warnings.insert(0, impact)
    preview_hash = schemas.compute_preview_hash(
        user_id=actor.user_id,
        kind=kind,
        term=term,
        scope=envelope["scope"],
        source_profile=envelope["source_profile"],
        source_format=envelope["source_format"],
        identity_status=schemas.IDENTITY_STATUS,
        adapter_version=schemas.ADAPTER_VERSION,
        base_revision=base_revision,
        records=[(dto, key) for dto, key, _ref in canonical],
    )
    expires_at = now + timedelta(seconds=PREVIEW_TTL_SECONDS)
    batch = AcademicImportBatch(
        user_id=actor.user_id,
        kind=kind,
        source_profile=envelope["source_profile"],
        source_format=envelope["source_format"],
        term=term,
        scope=envelope["scope"],
        status="previewed",
        preview_hash=preview_hash,
        adapter_version=schemas.ADAPTER_VERSION,
        base_revision=base_revision,
        result_revision=None,
        identity_status=schemas.IDENTITY_STATUS,
        created_at=now,
        expires_at=expires_at,
        source_file_sha256=source_file_sha256,
        source_file_name=source_file_name,
    )
    db.add(batch)
    db.flush()
    for dto, key, row_ref in canonical:
        db.add(
            AcademicImportRecord(
                batch_id=batch.id,
                payload_json=schemas.dto_json(dto),
                row_ref=row_ref,
                record_key=key,
            )
        )
    if replaces_id is not None and old is not None:
        old.status = "superseded"
    _audit(
        db,
        user_id=actor.user_id,
        batch_id=batch.id,
        action="preview",
        reason_code=None,
        record_count=len(canonical),
        now=now,
    )
    db.flush()
    result = {
        "batch_id": batch.id,
        "status": "previewed",
        "preview_hash": preview_hash,
        "kind": kind,
        "term": term,
        "scope": envelope["scope"],
        "identity_status": schemas.IDENTITY_STATUS,
        "adapter_version": schemas.ADAPTER_VERSION,
        "base_revision": base_revision,
        "record_count": len(canonical),
        "records": [dto for dto, _key, _ref in canonical],
        "warnings": list(warnings or []),
        "expires_at": iso(expires_at),
    }
    if flexible:
        result.update(terms=terms, term_groups=[{"term": t, "record_count": sum(dto["term"] == t for dto, _, _ in canonical)} for t in terms])
    return result


def _load_records(db: Session, batch_id: int) -> list[tuple[dict[str, Any], str, str]]:
    rows = db.scalars(
        select(AcademicImportRecord)
        .where(AcademicImportRecord.batch_id == batch_id)
        .order_by(AcademicImportRecord.record_key)
    ).all()
    return [(json.loads(row.payload_json), row.record_key, row.row_ref) for row in rows]


def _as_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _write_schedule(db: Session, batch: AcademicImportBatch, records, now: datetime) -> None:
    if batch.scope == "full":
        db.execute(
            delete(CourseMeeting).where(
                CourseMeeting.user_id == batch.user_id,
                CourseMeeting.term == batch.term,
            )
        )
        existing: dict[tuple, CourseMeeting] = {}
    else:
        rows = db.scalars(
            select(CourseMeeting).where(
                CourseMeeting.user_id == batch.user_id,
                CourseMeeting.term == batch.term,
            )
        ).all()
        existing = {
            (row.course_name, row.weekday, row.section_start, row.weeks_csv): row for row in rows
        }
    for dto, _key, _ref in records:
        weeks_csv = schemas.weeks_csv(dto["weeks"])
        identity = (dto["course_name"], dto["weekday"], dto["section_start"], weeks_csv)
        row = existing.get(identity)
        if row is None:
            db.add(
                CourseMeeting(
                    user_id=batch.user_id,
                    term=batch.term,
                    course_name=dto["course_name"],
                    teacher=dto["teacher"],
                    location=dto["location"],
                    campus=dto.get("campus"),
                    weekday=dto["weekday"],
                    section_start=dto["section_start"],
                    section_end=dto["section_end"],
                    weeks_csv=weeks_csv,
                    source_batch_id=batch.id,
                    created_at=now,
                    updated_at=now,
                )
            )
        else:
            row.teacher = dto["teacher"]
            row.location = dto["location"]
            row.campus = dto.get("campus")
            row.section_end = dto["section_end"]
            row.source_batch_id = batch.id
            row.updated_at = now


def _write_grades(db: Session, batch: AcademicImportBatch, records, now: datetime) -> None:
    target_terms = sorted({dto["term"] for dto, _, _ in records}) if batch.term == "__multi__" else [batch.term]
    if batch.scope == "full":
        db.execute(
            delete(GradeAttempt).where(
                GradeAttempt.user_id == batch.user_id,
                GradeAttempt.term.in_(target_terms),
            )
        )
        existing: dict[tuple, GradeAttempt] = {}
    else:
        rows = db.scalars(
            select(GradeAttempt).where(
                GradeAttempt.user_id == batch.user_id,
                GradeAttempt.term.in_(target_terms),
            )
        ).all()
        existing = {(row.term, row.course_name, row.attempt_key): row for row in rows}
    for dto, _key, _ref in records:
        identity = (dto["term"], dto["course_name"], dto["attempt_key"])
        row = existing.get(identity)
        if row is None:
            db.add(
                GradeAttempt(
                    user_id=batch.user_id,
                    term=dto["term"],
                    course_name=dto["course_name"],
                    course_kind=dto["course_kind"],
                    credit=_as_decimal(dto["credit"]),
                    score_raw=dto["score_raw"],
                    score_numeric=_as_decimal(dto["score_numeric"]),
                    gpa=_as_decimal(dto["gpa"]),
                    attempt_key=dto["attempt_key"],
                    source_batch_id=batch.id,
                    created_at=now,
                    updated_at=now,
                )
            )
        else:
            row.course_kind = dto["course_kind"]
            row.credit = _as_decimal(dto["credit"])
            row.score_raw = dto["score_raw"]
            row.score_numeric = _as_decimal(dto["score_numeric"])
            row.gpa = _as_decimal(dto["gpa"])
            row.source_batch_id = batch.id
            row.updated_at = now


def _write_facts(db: Session, batch: AcademicImportBatch, records, now: datetime) -> None:
    if batch.kind == "schedule":
        _write_schedule(db, batch, records, now)
    else:
        _write_grades(db, batch, records, now)
    db.flush()


def _checkpoint_after_facts() -> None:
    """测试注入异常用切点：事实已写、批次尚未 committed。"""


def _checkpoint_after_finish() -> None:
    """测试注入异常用切点：幂等结果已写、HTTP 事务尚未 commit。"""


def _is_lock_error(exc: OperationalError) -> bool:
    return db_locks.is_lock_contention(exc)


def is_lock_error(exc: OperationalError) -> bool:
    """供路由层复用同一 SQLite busy/locked 判定，避免两套分类标准。"""
    return _is_lock_error(exc)


def _lock_after_claim(
    db: Session,
    *,
    user_id: int,
    kind: str | None,
    term: str | None,
    expected_revision: int,
    batch_id: int | None = None,
) -> None:
    """claim 之后的锁冲突：回滚本事务，重读 MAX 判定 409，否则有界重试提示。

    未读到批次时 kind/term 未知，无法确认版本，一律 409 IMPORT_RETRY_LATER；
    绝不访问已被 rollback expire 的批次实例。
    """
    db.rollback()
    if kind is None or term is None:
        raise conflict("导入正在并发处理中，请稍后重试", "IMPORT_RETRY_LATER")
    try:
        terms = _batch_terms(db, batch_id) if term == "__multi__" and batch_id is not None else [term]
        if term == "__multi__" and batch_id is None:
            raise conflict("导入正在并发处理中，请稍后重试", "IMPORT_RETRY_LATER")
        current = _revision_for_terms(db, user_id, kind, term, terms)
    except OperationalError as exc:
        if not _is_lock_error(exc):
            raise
        current = None
    if current is not None and current != expected_revision:
        raise conflict("数据版本已变化，请重新预览后再提交", "REVISION_CONFLICT")
    raise conflict("导入正在并发处理中，请稍后重试", "IMPORT_RETRY_LATER")


def resolve_commit_lock(
    actor: Any, db: Session, batch_id: int, expected_revision: int
) -> None:
    """处理路由最终 ``db.commit()`` 的锁错误：回滚后重读批次身份与领域 MAX。

    只读取标量身份；读取本身再遇锁或批次不可见时不能确认版本，统一 409
    ``IMPORT_RETRY_LATER``，不触碰已过期实例，也不把锁错误留成 500。
    """
    db.rollback()
    try:
        row = db.execute(
            select(AcademicImportBatch.kind, AcademicImportBatch.term).where(
                AcademicImportBatch.id == batch_id,
                AcademicImportBatch.user_id == actor.user_id,
            )
        ).one_or_none()
    except OperationalError as exc:
        if not _is_lock_error(exc):
            raise
        row = None
    if row is None:
        raise conflict("导入正在并发处理中，请稍后重试", "IMPORT_RETRY_LATER")
    _lock_after_claim(
        db,
        user_id=actor.user_id,
        kind=row.kind,
        term=row.term,
        expected_revision=expected_revision,
        batch_id=batch_id,
    )


def commit_import(
    actor: Any, db: Session, batch_id: int, body: dict[str, Any]
) -> dict[str, Any]:
    action_payload = {
        "expected_revision": body["expected_revision"],
        "preview_hash": body["preview_hash"],
        "scope": body["scope"],
        "explicit_confirmation": True,
    }
    claimed = idempotency.claim(
        db,
        body["idempotency_key"],
        actor.user_id,
        COMMIT_ACTION,
        action_payload,
        target=str(batch_id),
    )
    if claimed.kind == "replay":
        return claimed.result or {}

    # claim 已取得真实写事务；从这里开始的所有读、校验、写、flush 都属于
    # “claim 之后”。任一步骤遇 SQLITE_BUSY/LOCKED 都走同一锁分类，避免 batch/record
    # 读取阶段的锁错误直接冒成 HTTP 500。标量在批次读取成功后立即捕获；批次本身
    # 一旦因锁回滚被 expire，处理器绝不再访问它。
    expected_revision = body["expected_revision"]
    batch_user_id = actor.user_id
    batch_kind: str | None = None
    batch_term: str | None = None
    try:
        batch = db.get(AcademicImportBatch, batch_id)
        if batch is None or batch.user_id != actor.user_id:
            raise AppError("BATCH_NOT_FOUND", "该导入批次不存在或已不可访问", 404)

        now = _now_naive()
        if batch.status == "expired" or (
            batch.status == "previewed" and batch.expires_at <= now
        ):
            raise conflict("预览已过期，请重新预览", "BATCH_EXPIRED")
        if batch.status == "superseded":
            raise conflict("该批次已被新的预览替代", "BATCH_SUPERSEDED")
        if batch.status == "committed":
            raise conflict("该批次已提交", "BATCH_ALREADY_COMMITTED")
        if batch.status != "previewed":
            raise conflict("该批次当前不可提交", "BATCH_NOT_EDITABLE")
        if body["scope"] != batch.scope:
            raise conflict("请求 scope 与批次 scope 不一致", "SCOPE_MISMATCH")
        if batch.source_profile not in schemas.SUPPORTED_SOURCE_PROFILES:
            raise AppError("UNSUPPORTED_SOURCE_PROFILE", "来源画像不是 p1_template", 422)
        if batch.identity_status != schemas.IDENTITY_STATUS:
            raise AppError("IDENTITY_NOT_SUBMITTABLE", "该预览身份来源不可提交", 422)

        batch_user_id = batch.user_id
        batch_kind = batch.kind
        batch_term = batch.term
        records = _load_records(db, batch.id)
        if body["preview_hash"] != batch.preview_hash:
            raise conflict("preview_hash 不匹配", "PREVIEW_HASH_MISMATCH")
        recomputed = schemas.compute_preview_hash(
            user_id=batch.user_id,
            kind=batch.kind,
            term=batch.term,
            scope=batch.scope,
            source_profile=batch.source_profile,
            source_format=batch.source_format,
            identity_status=batch.identity_status,
            adapter_version=batch.adapter_version,
            base_revision=batch.base_revision,
            records=[(dto, key) for dto, key, _ref in records],
        )
        if recomputed != batch.preview_hash:
            raise conflict("预览内容与 preview_hash 不再一致", "PREVIEW_HASH_MISMATCH")

        if expected_revision != batch.base_revision:
            raise conflict("expected_revision 与预览基准不一致", "REVISION_CONFLICT")
        target_terms = sorted({dto["term"] for dto, _, _ in records}) if batch_term == "__multi__" else [batch_term]
        lock_terms = sorted(set(target_terms) | {"__multi__"}) if batch_term == "__multi__" else target_terms
        for lock_term in lock_terms:
            db_locks.lock_import_domain(db, user_id=batch_user_id, kind=batch_kind, term=lock_term)
        current = _revision_for_terms(db, batch_user_id, batch_kind, batch_term, target_terms)
        if current != expected_revision:
            raise conflict("数据版本已变化，请重新预览后再提交", "REVISION_CONFLICT")
        result_revision = expected_revision + 1
        _write_facts(db, batch, records, now)
        _checkpoint_after_facts()
        db.execute(
            update(AcademicImportBatch)
            .where(
                AcademicImportBatch.user_id == batch.user_id,
                AcademicImportBatch.kind == batch.kind,
                AcademicImportBatch.term == batch.term,
                AcademicImportBatch.scope == batch.scope,
                AcademicImportBatch.status == "committed",
                AcademicImportBatch.id != batch.id,
            )
            .values(status="superseded")
        )
        batch.status = "committed"
        batch.result_revision = result_revision
        _audit(
            db,
            user_id=batch.user_id,
            batch_id=batch.id,
            action="commit",
            reason_code=None,
            record_count=_record_count(records),
            now=now,
        )
        result = {
            "committed": True,
            "record_count": _record_count(records),
            "revision": result_revision,
        }
        if batch.source_profile == schemas.FLEXIBLE_SOURCE_PROFILE:
            result["terms"] = target_terms
        idempotency.finish(
            db,
            body["idempotency_key"],
            actor.user_id,
            COMMIT_ACTION,
            action_payload,
            result,
            target=str(batch_id),
        )
        _checkpoint_after_finish()
        db.flush()
        return result
    except OperationalError as exc:
        if not _is_lock_error(exc):
            raise
        _lock_after_claim(
            db,
            user_id=batch_user_id,
            kind=batch_kind,
            term=batch_term,
            expected_revision=expected_revision,
            batch_id=batch_id,
        )
        raise  # pragma: no cover - _lock_after_claim 必定抛出
