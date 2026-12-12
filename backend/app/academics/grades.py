"""Student-owned grade reads and separate graduation and degree checks."""
from __future__ import annotations

import json

from sqlalchemy import select

from app.academics import rules
from app.core.clock import iso
from app.core.errors import AppError, invalid
from app.db.models import AcademicGraduationRule, GradeAttempt
from app.knowledge.sources import build_source_ref, unlinked_source_ref


def read_grades(actor, db, term: str | None = None) -> dict:
    if term is not None:
        if not isinstance(term, str) or not term.strip() or len(term) > 32:
            raise invalid("term 必须是 1–32 字符的学期")
        term = term.strip()
    query = select(GradeAttempt).where(GradeAttempt.user_id == actor.user_id)
    if term is not None:
        query = query.where(GradeAttempt.term == term)
    attempts = db.scalars(query.order_by(GradeAttempt.term, GradeAttempt.id)).all()
    items = []
    for attempt in attempts:
        source_ref = unlinked_source_ref()
        if attempt.source_batch_id is not None:
            try:
                source_ref = build_source_ref(actor, db, "academic_batch", attempt.source_batch_id)
            except AppError as exc:
                if exc.code != "NOT_FOUND":
                    raise
        items.append({
            "id": attempt.id,
            "term": attempt.term,
            "course_name": attempt.course_name,
            "course_kind": attempt.course_kind,
            "credit": attempt.credit,
            "score_raw": attempt.score_raw,
            "score_numeric": attempt.score_numeric,
            "gpa": attempt.gpa,
            "attempt_key": attempt.attempt_key,
            "created_at": iso(attempt.created_at),
            "source_ref": source_ref,
        })
    courses = []
    for attempt in rules.select_effective_attempts(items):
        courses.append({
            "course_name": attempt["course_name"],
            "attempt_count": sum(item["course_name"] == attempt["course_name"] for item in items),
            "effective_attempt_id": attempt["id"],
            "credit": attempt["credit"],
            "score_numeric": attempt["score_numeric"],
            "gpa": attempt["gpa"],
            "source_ref": attempt["source_ref"],
        })
    return {"term": term, "items": items, "courses": courses}


def read_graduation(actor, db) -> dict:
    attempts = read_grades(actor, db)["items"]
    response = {"student": {"department": actor.department, "grade": actor.grade}}
    for kind in ("graduation", "degree"):
        rule = None
        if (
            actor.department is not None and actor.department.strip()
            and actor.grade is not None and actor.grade.strip()
        ):
            rule = db.scalar(select(AcademicGraduationRule).where(
                AcademicGraduationRule.department == actor.department,
                AcademicGraduationRule.grade == actor.grade,
                AcademicGraduationRule.kind == kind,
                AcademicGraduationRule.status == "published",
            ))
        source_ref = None
        if rule is not None:
            try:
                source_ref = build_source_ref(actor, db, "knowledge_version", rule.source_version_id)
            except AppError as exc:
                if exc.code != "NOT_FOUND":
                    raise
        evaluation = rules.evaluate_rule(
            json.loads(rule.rule_json) if rule is not None else None,
            attempts,
            rule_source_usable=source_ref is not None and source_ref["usable"],
        )
        response[kind] = {
            "kind": kind,
            "status": evaluation["status"],
            "reason_code": evaluation["reason_code"],
            "rule": {"version_no": rule.version_no, "source_ref": source_ref} if source_ref is not None else None,
            "items": evaluation["items"],
            "totals": evaluation["totals"],
        }
    return response
