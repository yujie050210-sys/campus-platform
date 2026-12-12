"""Strict synthetic-rule validation and database-independent academic evaluation."""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal

from app.core.errors import invalid

_REQUIREMENT_KEYS = {
    "id", "title", "kind", "courses", "alternatives",
    "min_credit", "min_gpa", "pass_score",
}
_KINDS = ("credit_sum", "gpa_avg")
_ZERO = Decimal("0")


def _decimal(value: int | float | Decimal) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _valid_text(value: object, maximum: int) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= maximum


def _valid_threshold(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return False
    number = _decimal(value)
    return number.is_finite() and number >= _ZERO


def validate_rule_json(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != {"requirements"}:
        raise invalid("rule_json 必须是仅含 requirements 的对象")
    requirements = value["requirements"]
    if not isinstance(requirements, list) or not 1 <= len(requirements) <= 64:
        raise invalid("requirements 必须包含 1..64 项")
    seen_ids = set()
    for requirement in requirements:
        if not isinstance(requirement, dict) or set(requirement) != _REQUIREMENT_KEYS:
            raise invalid("规则项必须包含且仅包含规定的 8 个字段")
        if not _valid_text(requirement["id"], 32):
            raise invalid("规则项 id 必须是 1..32 字符的字符串")
        if requirement["id"] in seen_ids:
            raise invalid("规则项 id 不得重复")
        seen_ids.add(requirement["id"])
        if not _valid_text(requirement["title"], 64):
            raise invalid("规则项 title 必须是 1..64 字符的字符串")
        if requirement["kind"] not in _KINDS:
            raise invalid("未知的规则算子")
        for field, minimum in (("courses", 1), ("alternatives", 0)):
            courses = requirement[field]
            if (
                not isinstance(courses, list)
                or not minimum <= len(courses) <= 64
                or any(not _valid_text(course, 64) for course in courses)
            ):
                raise invalid(f"{field} 必须是符合长度限制的课程名数组")
        threshold = "min_credit" if requirement["kind"] == "credit_sum" else "min_gpa"
        unused_threshold = "min_gpa" if threshold == "min_credit" else "min_credit"
        if not _valid_threshold(requirement[threshold]):
            raise invalid(f"{threshold} 必须是非负有限数字，且不得为 bool")
        if requirement[unused_threshold] is not None:
            raise invalid(f"{unused_threshold} 必须为 null")
        if requirement["pass_score"] is not None:
            raise invalid("pass_score 必须为 null")
    return deepcopy(value)


def _attempt_rank(attempt: dict) -> tuple:
    score = attempt["score_numeric"]
    return (
        score is not None,
        _decimal(score) if score is not None else _ZERO,
        attempt["term"], attempt["attempt_key"], attempt["id"],
    )


def select_effective_attempts(attempts: list[dict]) -> list[dict]:
    selected = {}
    for attempt in attempts:
        course = attempt["course_name"]
        if course not in selected or _attempt_rank(attempt) > _attempt_rank(selected[course]):
            selected[course] = attempt
    return [selected[course] for course in sorted(selected)]


def _evaluate_requirement(
    requirement: dict,
    effective: dict[str, dict],
    *,
    has_attempts: bool,
    rule_source_usable: bool,
) -> dict:
    is_credit = requirement["kind"] == "credit_sum"
    required = _decimal(requirement["min_credit"] if is_credit else requirement["min_gpa"])
    course_names = set(requirement["courses"]) | set(requirement["alternatives"])
    matched = [attempt for course, attempt in effective.items() if course in course_names]
    item = {
        "id": requirement["id"], "title": requirement["title"],
        "status": "unknown", "reason_code": None,
        "required": required, "earned": None, "deficit": None,
    }
    if not rule_source_usable or any(
        attempt["source_ref"].get("usable") is not True for attempt in matched
    ):
        item["reason_code"] = "source_blocked"
        return item
    if not has_attempts:
        item["reason_code"] = "grade_missing"
        return item
    field = "credit" if is_credit else "gpa"
    if any(attempt[field] is None for attempt in matched) or (
        not is_credit
        and (not matched or any(course not in effective for course in requirement["courses"]))
    ):
        item["reason_code"] = "rule_indeterminate"
        return item
    earned = sum((_decimal(attempt[field]) for attempt in matched), _ZERO)
    if not is_credit:
        earned /= len(matched)
    item.update(
        status="met" if earned >= required else "unmet",
        earned=earned, deficit=max(_ZERO, required - earned),
    )
    return item


def _credit_totals(requirements: list[dict], items: list[dict]) -> dict:
    credit_items = [
        item for requirement, item in zip(requirements, items)
        if requirement["kind"] == "credit_sum"
    ]
    if not credit_items:
        return {"required": None, "earned": None, "deficit": None}
    required = sum((item["required"] for item in credit_items), _ZERO)
    earned = None if any(item["earned"] is None for item in credit_items) else sum(
        (item["earned"] for item in credit_items), _ZERO,
    )
    return {
        "required": required,
        "earned": earned,
        "deficit": None if earned is None else max(_ZERO, required - earned),
    }


def evaluate_rule(
    rule_json: dict | None,
    attempts: list[dict],
    *,
    rule_source_usable: bool = True,
) -> dict:
    if rule_json is None:
        return {
            "status": "unknown", "reason_code": "rule_missing", "items": [],
            "totals": {"required": None, "earned": None, "deficit": None},
        }
    requirements = validate_rule_json(rule_json)["requirements"]
    effective = {
        attempt["course_name"]: attempt for attempt in select_effective_attempts(attempts)
    }
    items = [
        _evaluate_requirement(
            requirement, effective,
            has_attempts=bool(attempts), rule_source_usable=rule_source_usable,
        )
        for requirement in requirements
    ]
    first_unknown = next((item for item in items if item["status"] == "unknown"), None)
    status = "unknown" if first_unknown is not None else (
        "unmet" if any(item["status"] == "unmet" for item in items) else "met"
    )
    return {
        "status": status,
        "reason_code": first_unknown["reason_code"] if first_unknown is not None else None,
        "items": items,
        "totals": _credit_totals(requirements, items),
    }
