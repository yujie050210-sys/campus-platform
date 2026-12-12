"""B08-B1 canonical DTO 校验、稳定业务键与 preview_hash 规范化。

拒绝优先级（冻结 §3.1/§4.2.1）：身份字段 ``IDENTITY_SOURCE_FORBIDDEN`` >
其他未知字段 ``UNKNOWN_FIELD`` > 其他 DTO 校验。字段串的 strip 只用于判空与长度，
``course_name`` / ``score_raw`` 等原始串原样入库、原样回显。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.errors import AppError

KINDS = ("schedule", "grades")
SCOPES = ("partial", "full")
SOURCE_FORMATS = ("xlsx", "csv", "tsv", "pdf", "json")
SOURCE_PROFILE = "p1_template"
FLEXIBLE_SOURCE_PROFILE = "flexible_v1"
SUPPORTED_SOURCE_PROFILES = (SOURCE_PROFILE, FLEXIBLE_SOURCE_PROFILE)
IDENTITY_STATUS = "user_attested"
ADAPTER_VERSION = "p1-v1"

IDENTITY_KEYS = frozenset({"identity_status", "source_type", "matched", "browser_observed"})

PREVIEW_KEYS = frozenset(
    {
        "kind",
        "term",
        "source_profile",
        "source_format",
        "scope",
        "records",
        "raw_text",
        "replaces_batch_id",
        "layout",
    }
)
COMMIT_KEYS = frozenset(
    {"expected_revision", "preview_hash", "idempotency_key", "explicit_confirmation", "scope"}
)
COMMIT_FORBIDDEN_KEYS = frozenset({"records", "raw_text", "file", "file_bytes"})

SCHEDULE_KEYS = frozenset(
    {
        "course_name",
        "teacher",
        "location",
        "campus",
        "weekday",
        "section_start",
        "section_end",
        "weeks",
        "term",
    }
)
GRADE_KEYS = frozenset(
    {
        "course_name",
        "course_kind",
        "credit",
        "score_raw",
        "score_numeric",
        "gpa",
        "attempt_key",
        "term",
    }
)
RECORD_KEYS = {"schedule": SCHEDULE_KEYS, "grades": GRADE_KEYS}

_SCORE_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_TWO_PLACES = Decimal("0.01")


def _invalid(code: str, message: str, detail: dict[str, Any] | None = None) -> AppError:
    return AppError(code, message, 422, detail)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def find_identity_key(value: Any) -> str | None:
    if isinstance(value, dict):
        for key, child in value.items():
            if isinstance(key, str) and key in IDENTITY_KEYS:
                return key
            found = find_identity_key(child)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = find_identity_key(child)
            if found:
                return found
    return None


def assert_identity_free(value: Any) -> None:
    key = find_identity_key(value)
    if key:
        raise _invalid("IDENTITY_SOURCE_FORBIDDEN", "身份来源字段不可由客户端提交", {"field": key})


def assert_finite_numbers(value: Any) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise _invalid("INVALID_NUMBER", "数值必须是有限数")
    if isinstance(value, Decimal) and not value.is_finite():
        raise _invalid("INVALID_NUMBER", "数值必须是有限数")
    if isinstance(value, dict):
        for child in value.values():
            assert_finite_numbers(child)
    elif isinstance(value, list):
        for child in value:
            assert_finite_numbers(child)


def reject_unknown_fields(obj: dict[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise _invalid("UNKNOWN_FIELD", "请求包含未知字段", {"fields": unknown})


def precheck_preview(body: Any) -> None:
    assert_identity_free(body)
    if not isinstance(body, dict):
        return
    allowed_keys = PREVIEW_KEYS
    if body.get("source_profile") == FLEXIBLE_SOURCE_PROFILE:
        allowed_keys = PREVIEW_KEYS | {"column_mapping", "confirmed_terms"}
    reject_unknown_fields(body, allowed_keys)
    records = body.get("records")
    kind = body.get("kind")
    allowed = RECORD_KEYS.get(kind) if isinstance(kind, str) else None
    if isinstance(records, list):
        for item in records:
            if isinstance(item, dict):
                reject_unknown_fields(item, allowed or (SCHEDULE_KEYS | GRADE_KEYS))
    assert_finite_numbers(body)


def precheck_commit(body: Any) -> None:
    assert_identity_free(body)
    if not isinstance(body, dict):
        return
    forbidden = sorted(set(body) & COMMIT_FORBIDDEN_KEYS)
    if forbidden:
        raise _invalid("COMMIT_PAYLOAD_FORBIDDEN", "commit 不允许携带记录或文件字节", {"fields": forbidden})
    reject_unknown_fields(body, COMMIT_KEYS)
    assert_finite_numbers(body)


def _required(obj: dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise _invalid("MISSING_FIELD", "缺少必填字段", {"field": key})
    return obj[key]


def _text(
    obj: dict[str, Any],
    key: str,
    *,
    required: bool,
    max_length: int,
    preserve: bool,
) -> str | None:
    if key not in obj or obj[key] is None:
        if required:
            raise _invalid("MISSING_FIELD", "缺少必填字段", {"field": key})
        return None
    value = obj[key]
    if not isinstance(value, str):
        raise _invalid("TYPE_MISMATCH", "字段类型不正确", {"field": key})
    stripped = value.strip()
    if not stripped:
        if required:
            raise _invalid("MISSING_FIELD", "必填字段不能为空", {"field": key})
        # 冻结 §6.5/原始字符串保真：strip 只用于判空与长度校验；可选字段即使
        # 全为空白，也必须按原串保存，不能归一成空串。
        return value if preserve else ""
    if len(stripped) > max_length:
        raise _invalid("FIELD_TOO_LONG", "字段长度超出上限", {"field": key})
    return value if preserve else stripped


def _integer(
    obj: dict[str, Any], key: str, *, minimum: int, maximum: int, required: bool = True
) -> int:
    value = _required(obj, key) if required else obj.get(key)
    if not _is_int(value):
        raise _invalid("TYPE_MISMATCH", "字段必须是整数", {"field": key})
    if value < minimum or value > maximum:
        raise _invalid("FIELD_OUT_OF_RANGE", "整数超出允许范围", {"field": key})
    return value


def _decimal_value(
    value: Any, *, field: str, maximum: Decimal, required: bool = False
) -> Decimal | None:
    if value is None:
        if required:
            raise _invalid("MISSING_FIELD", "缺少必填字段", {"field": field})
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, str)):
        raise _invalid("TYPE_MISMATCH", "字段必须是数值", {"field": field})
    if isinstance(value, float) and not math.isfinite(value):
        raise _invalid("INVALID_NUMBER", "数值必须是有限数", {"field": field})
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise _invalid("INVALID_NUMBER", "数值字段不是合法数字", {"field": field})
        try:
            parsed = Decimal(raw)
        except InvalidOperation as exc:
            raise _invalid("INVALID_NUMBER", "数值字段不是合法数字", {"field": field}) from exc
    else:
        try:
            parsed = Decimal(str(value))
        except InvalidOperation as exc:
            raise _invalid("INVALID_NUMBER", "数值字段不是合法数字", {"field": field}) from exc
    if not parsed.is_finite():
        raise _invalid("INVALID_NUMBER", "数值必须是有限数", {"field": field})
    try:
        quantized = parsed.quantize(_TWO_PLACES)
    except InvalidOperation as exc:
        raise _invalid("INVALID_NUMBER", "数值字段精度不合法", {"field": field}) from exc
    if quantized != parsed:
        raise _invalid("INVALID_NUMBER", "数值字段最多两位小数", {"field": field})
    if quantized < 0 or quantized > maximum:
        raise _invalid("FIELD_OUT_OF_RANGE", "数值超出允许范围", {"field": field})
    if quantized == 0:
        return Decimal("0.00")
    return quantized


def _weeks(obj: dict[str, Any]) -> list[int]:
    value = _required(obj, "weeks")
    if not isinstance(value, list):
        raise _invalid("TYPE_MISMATCH", "weeks 必须是整数数组", {"field": "weeks"})
    if not value:
        raise _invalid("MISSING_FIELD", "weeks 不能为空", {"field": "weeks"})
    result: set[int] = set()
    for item in value:
        if not _is_int(item):
            raise _invalid("TYPE_MISMATCH", "weeks 元素必须是整数", {"field": "weeks"})
        if item < 1 or item > 30:
            raise _invalid("FIELD_OUT_OF_RANGE", "weeks 元素超出 1..30", {"field": "weeks"})
        result.add(item)
    return sorted(result)


def weeks_csv(weeks: list[int]) -> str:
    return ",".join(str(item) for item in weeks)


def derive_score_numeric(score_raw: str) -> Decimal | None:
    text = score_raw.strip()
    if not _SCORE_RE.fullmatch(text):
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0 or value > 100:
        return None
    try:
        quantized = value.quantize(_TWO_PLACES)
    except InvalidOperation:
        return None
    if quantized == 0:
        return Decimal("0.00")
    return quantized


def normalize_schedule(record: dict[str, Any], envelope_term: str) -> dict[str, Any]:
    course_name = _text(record, "course_name", required=True, max_length=200, preserve=True)
    teacher = _text(record, "teacher", required=False, max_length=100, preserve=True)
    location = _text(record, "location", required=False, max_length=200, preserve=True)
    weekday = _integer(record, "weekday", minimum=1, maximum=7)
    section_start = _integer(record, "section_start", minimum=1, maximum=16)
    section_end = _integer(record, "section_end", minimum=1, maximum=16)
    if section_end < section_start:
        raise _invalid("FIELD_OUT_OF_RANGE", "section_end 不能小于 section_start")
    weeks = _weeks(record)
    term = _text(record, "term", required=True, max_length=32, preserve=False)
    if term in {"__multi__", "__auto__"}:
        raise _invalid("VALIDATION_ERROR", "term 是内部保留值")
    if term != envelope_term:
        raise _invalid("TERM_MISMATCH", "逐行 term 必须等于 envelope term", {"field": "term"})
    campus = record.get("campus")
    if campus is not None:
        if not isinstance(campus, str):
            raise _invalid("VALIDATION_ERROR", "campus 必须是字符串或 null", {"field": "campus"})
        campus = campus.strip() or None
        if campus is not None and len(campus) > 64:
            raise _invalid("VALIDATION_ERROR", "campus 长度必须在 1..64 内", {"field": "campus"})
    return {
        "course_name": course_name,
        "teacher": teacher,
        "location": location,
        "campus": campus,
        "weekday": weekday,
        "section_start": section_start,
        "section_end": section_end,
        "weeks": weeks,
        "term": term,
    }


def normalize_grade(record: dict[str, Any], envelope_term: str) -> dict[str, Any]:
    course_name = _text(record, "course_name", required=True, max_length=200, preserve=True)
    course_kind = _text(record, "course_kind", required=False, max_length=32, preserve=True)
    credit = _decimal_value(record.get("credit"), field="credit", maximum=Decimal("30"))
    score_raw = _text(record, "score_raw", required=True, max_length=32, preserve=True)
    gpa = _decimal_value(record.get("gpa"), field="gpa", maximum=Decimal("5"))
    attempt_value = record.get("attempt_key")
    if attempt_value is None or attempt_value == "":
        if attempt_value == "":
            raise _invalid("MISSING_FIELD", "attempt_key 不能为空", {"field": "attempt_key"})
        attempt_key = "default"
    else:
        if not isinstance(attempt_value, str):
            raise _invalid("TYPE_MISMATCH", "attempt_key 必须是字符串", {"field": "attempt_key"})
        stripped = attempt_value.strip()
        if not stripped:
            raise _invalid("MISSING_FIELD", "attempt_key 不能为空", {"field": "attempt_key"})
        if len(stripped) > 64:
            raise _invalid("FIELD_TOO_LONG", "attempt_key 长度超出上限", {"field": "attempt_key"})
        attempt_key = stripped
    derived = derive_score_numeric(score_raw)
    if "score_numeric" in record:
        client_value = record["score_numeric"]
        if client_value is None:
            if derived is not None:
                raise _invalid("SCORE_DERIVATION_CONFLICT", "客户端 score_numeric 与服务端派生不一致")
        else:
            parsed_client = _decimal_value(client_value, field="score_numeric", maximum=Decimal("100"))
            if parsed_client != derived:
                raise _invalid("SCORE_DERIVATION_CONFLICT", "客户端 score_numeric 与服务端派生不一致")
    term = _text(record, "term", required=True, max_length=32, preserve=False)
    if term in {"__multi__", "__auto__"}:
        raise _invalid("VALIDATION_ERROR", "term 是内部保留值")
    if term != envelope_term:
        raise _invalid("TERM_MISMATCH", "逐行 term 必须等于 envelope term", {"field": "term"})
    return {
        "course_name": course_name,
        "course_kind": course_kind,
        "credit": credit,
        "score_raw": score_raw,
        "score_numeric": derived,
        "gpa": gpa,
        "attempt_key": attempt_key,
        "term": term,
    }


def normalize_record(kind: str, record: Any, envelope_term: str) -> dict[str, Any]:
    if not isinstance(record, dict):
        raise _invalid("TYPE_MISMATCH", "records 元素必须是对象")
    allowed = RECORD_KEYS[kind]
    reject_unknown_fields(record, allowed)
    if kind == "schedule":
        return normalize_schedule(record, envelope_term)
    return normalize_grade(record, envelope_term)


def validate_preview_envelope(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise _invalid("TYPE_MISMATCH", "请求体必须是对象")
    if body.get("source_profile") == FLEXIBLE_SOURCE_PROFILE:
        return _flexible_envelope(body)
    kind = _required(body, "kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise _invalid("VALIDATION_ERROR", "kind 只支持 schedule 或 grades")
    term = _required(body, "term")
    if not isinstance(term, str):
        raise _invalid("TYPE_MISMATCH", "term 必须是字符串", {"field": "term"})
    term = term.strip()
    if term in {"__multi__", "__auto__"}:
        raise _invalid("VALIDATION_ERROR", "term 是内部保留值")
    if not term:
        raise _invalid("MISSING_FIELD", "term 不能为空", {"field": "term"})
    if len(term) > 32:
        raise _invalid("FIELD_TOO_LONG", "term 长度超出上限", {"field": "term"})
    source_profile = _required(body, "source_profile")
    if source_profile != SOURCE_PROFILE:
        raise _invalid("UNSUPPORTED_SOURCE_PROFILE", "本批仅支持 p1_template")
    source_format = _required(body, "source_format")
    if not isinstance(source_format, str) or source_format not in SOURCE_FORMATS:
        raise _invalid("VALIDATION_ERROR", "source_format 不受支持")
    scope = _required(body, "scope")
    if not isinstance(scope, str) or scope not in SCOPES:
        raise _invalid("VALIDATION_ERROR", "scope 只支持 partial 或 full")
    replaces = body.get("replaces_batch_id")
    if replaces is not None:
        if not _is_int(replaces):
            raise _invalid("TYPE_MISMATCH", "replaces_batch_id 必须是整数", {"field": "replaces_batch_id"})
        if replaces < 1:
            raise _invalid("FIELD_OUT_OF_RANGE", "replaces_batch_id 必须为正整数")
    records = body.get("records")
    raw_text = body.get("raw_text")
    if records is not None and raw_text is not None:
        raise _invalid("AMBIGUOUS_INPUT", "records 与 raw_text 不能同时提供")
    if records is not None and not isinstance(records, list):
        raise _invalid("TYPE_MISMATCH", "records 必须是数组", {"field": "records"})
    if raw_text is not None and not isinstance(raw_text, str):
        raise _invalid("TYPE_MISMATCH", "raw_text 必须是字符串", {"field": "raw_text"})
    layout = body.get("layout", "table")
    if not isinstance(layout, str) or layout not in {"table", "grid"}:
        raise _invalid("VALIDATION_ERROR", "layout 只支持 table 或 grid")
    if layout == "grid" and (kind != "schedule" or source_format not in {"xlsx", "csv", "tsv"}):
        raise _invalid("VALIDATION_ERROR", "grid 仅支持 schedule 的 XLSX/CSV/TSV")
    return {
        "layout": layout,
        "kind": kind,
        "term": term,
        "source_profile": source_profile,
        "source_format": source_format,
        "scope": scope,
        "records": records,
        "raw_text": raw_text,
        "replaces_batch_id": replaces,
    }


def _flexible_envelope(body: dict[str, Any]) -> dict[str, Any]:
    kind, fmt, scope = body.get("kind"), body.get("source_format"), body.get("scope")
    if kind not in KINDS or fmt not in (*SOURCE_FORMATS, "html") or scope not in SCOPES:
        raise _invalid("VALIDATION_ERROR", "kind/source_format/scope 不受支持")
    term = body.get("term", "")
    if not isinstance(term, str) or len(term.strip()) > 32:
        raise _invalid("VALIDATION_ERROR", "term 必须为不超过 32 字符的字符串")
    term = term.strip()
    if kind == "schedule" and (not term or term in {"__auto__", "__multi__"}):
        raise _invalid("VALIDATION_ERROR", "课表必须提供真实学期")
    if kind == "grades":
        term = term or "__auto__"
    mapping = body.get("column_mapping")
    if mapping is not None and (not isinstance(mapping, dict) or len(mapping) > 16):
        raise _invalid("VALIDATION_ERROR", "column_mapping 必须是字段映射对象")
    terms = body.get("confirmed_terms")
    if terms is not None and (not isinstance(terms, list) or not 1 <= len(terms) <= 32 or any(
        not isinstance(t, str) or not t.strip() or len(t) > 32 or t in {"__multi__", "__auto__"} for t in terms
    )):
        raise _invalid("VALIDATION_ERROR", "confirmed_terms 必须是真实学期列表")
    # Reuse the unchanged strict envelope validator for common scalar contracts.
    common = {k: v for k, v in body.items() if k not in {"column_mapping", "confirmed_terms"}}
    common.update(source_profile=SOURCE_PROFILE, source_format="csv" if fmt == "html" else fmt,
                  term="flexible-internal" if term in {"__auto__", "__multi__"} else term)
    if common.get("layout") == "grid" and fmt == "html":
        common["source_format"] = "csv"
    normalized = validate_preview_envelope(common)
    normalized.update(source_profile=FLEXIBLE_SOURCE_PROFILE, source_format=fmt, term=term,
                      column_mapping=mapping, confirmed_terms=terms)
    return normalized


def normalize_commit_body(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise _invalid("TYPE_MISMATCH", "commit 请求体必须是对象")
    expected = _required(body, "expected_revision")
    if not _is_int(expected):
        raise _invalid("TYPE_MISMATCH", "expected_revision 必须是整数")
    if expected < 0:
        raise _invalid("FIELD_OUT_OF_RANGE", "expected_revision 不能为负数")
    preview_hash = _required(body, "preview_hash")
    if not isinstance(preview_hash, str):
        raise _invalid("TYPE_MISMATCH", "preview_hash 必须是字符串")
    if not preview_hash:
        raise _invalid("MISSING_FIELD", "preview_hash 不能为空")
    key = _required(body, "idempotency_key")
    if not isinstance(key, str):
        raise _invalid("TYPE_MISMATCH", "idempotency_key 必须是字符串")
    if not key:
        raise _invalid("MISSING_FIELD", "idempotency_key 不能为空")
    if len(key) > 80:
        raise _invalid("FIELD_TOO_LONG", "idempotency_key 长度不能超过 80")
    confirmation = _required(body, "explicit_confirmation")
    if confirmation is not True:
        raise _invalid("CONFIRMATION_REQUIRED", "必须显式确认导入")
    scope = _required(body, "scope")
    if not isinstance(scope, str) or scope not in SCOPES:
        raise _invalid("VALIDATION_ERROR", "scope 只支持 partial 或 full")
    return {
        "expected_revision": expected,
        "preview_hash": preview_hash,
        "idempotency_key": key,
        "explicit_confirmation": True,
        "scope": scope,
    }


def make_record_key(kind: str, dto: dict[str, Any]) -> str:
    if kind == "schedule":
        identity = [
            dto["term"],
            dto["course_name"],
            dto["weekday"],
            dto["section_start"],
            weeks_csv(dto["weeks"]),
        ]
        return "s|" + json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
    identity = [dto["term"], dto["course_name"], dto["attempt_key"]]
    return "g|" + json.dumps(identity, ensure_ascii=False, separators=(",", ":"))


def _hash_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, list):
        return [_hash_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _hash_value(child) for key, child in value.items()}
    return value


def _hash_record(dto: dict[str, Any], record_key: str) -> dict[str, Any]:
    payload = dict(dto)
    if payload.get("campus") is None:
        payload.pop("campus", None)
    payload["record_key"] = record_key
    return _hash_value(payload)


def compute_preview_hash(
    *,
    user_id: int,
    kind: str,
    term: str,
    scope: str,
    source_profile: str,
    source_format: str,
    identity_status: str,
    adapter_version: str,
    base_revision: int,
    records: list[tuple[dict[str, Any], str]],
) -> str:
    ordered = sorted(records, key=lambda item: item[1])
    payload = {
        "user_id": user_id,
        "kind": kind,
        "term": term,
        "scope": scope,
        "source_profile": source_profile,
        "source_format": source_format,
        "identity_status": identity_status,
        "adapter_version": adapter_version,
        "base_revision": base_revision,
        "records": [_hash_record(dto, key) for dto, key in ordered],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def dto_json(dto: dict[str, Any]) -> str:
    """规范化 DTO 的确定性 JSON（Decimal 统一为两位小数字符串）。"""
    return json.dumps(_hash_value(dto), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def normalize_configuration_key(value: Any, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise _invalid("VALIDATION_ERROR", f"{field} 必须是 1..{maximum} 字符", {"field": field})
    return value.strip()


def _configuration_object(value: Any, keys: set[str], field: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - keys:
        raise _invalid("VALIDATION_ERROR", f"{field} 必须是合法对象", {"field": field})
    return value


def _configuration_date(value: Any, field: str) -> date:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise _invalid("VALIDATION_ERROR", f"{field} 必须是 YYYY-MM-DD 日期", {"field": field})


def normalize_calendar_body(body: Any) -> dict[str, Any]:
    body = _configuration_object(body, {"start_date", "total_weeks", "events"}, "calendar")
    start_date = _configuration_date(body.get("start_date"), "start_date")
    if start_date.isoweekday() != 1:
        raise _invalid("VALIDATION_ERROR", "start_date 必须为周一", {"field": "start_date"})
    total_weeks = body.get("total_weeks")
    if not _is_int(total_weeks) or not 1 <= total_weeks <= 30:
        raise _invalid("VALIDATION_ERROR", "total_weeks 必须为 1..30 整数", {"field": "total_weeks"})
    try:
        last_date = start_date + timedelta(days=total_weeks * 7 - 1)
    except OverflowError as exc:
        raise _invalid("VALIDATION_ERROR", "学期日期越界", {"field": "start_date"}) from exc
    raw_events = body.get("events")
    if not isinstance(raw_events, list):
        raise _invalid("VALIDATION_ERROR", "events 必须是数组", {"field": "events"})
    events = []
    dates: set[date] = set()
    for raw in raw_events:
        raw = _configuration_object(raw, {"date", "kind", "label"}, "events")
        event_date = _configuration_date(raw.get("date"), "date")
        if not start_date <= event_date <= last_date or event_date in dates:
            raise _invalid("VALIDATION_ERROR", "事件日期必须在学期内且不得重复", {"field": "date"})
        kind = raw.get("kind")
        if not isinstance(kind, str) or kind not in {"holiday", "suspension"}:
            raise _invalid("VALIDATION_ERROR", "kind 必须为 holiday 或 suspension", {"field": "kind"})
        label = raw.get("label")
        if label is not None and (not isinstance(label, str) or len(label) > 100):
            raise _invalid("VALIDATION_ERROR", "label 长度不能超过 100", {"field": "label"})
        dates.add(event_date)
        events.append({"date": event_date, "kind": kind, "label": label})
    return {"start_date": start_date, "total_weeks": total_weeks, "events": events}


def normalize_bell_schedule_body(body: Any) -> dict[str, Any]:
    body = _configuration_object(body, {"sections"}, "bell_schedule")
    raw_sections = body.get("sections")
    if not isinstance(raw_sections, list):
        raise _invalid("VALIDATION_ERROR", "sections 必须是数组", {"field": "sections"})
    sections = []
    seen: set[int] = set()
    for raw in raw_sections:
        raw = _configuration_object(raw, {"section_no", "start_time", "end_time"}, "sections")
        section_no = raw.get("section_no")
        if not _is_int(section_no) or not 1 <= section_no <= 16 or section_no in seen:
            raise _invalid("VALIDATION_ERROR", "section_no 必须为不重复的 1..16 整数", {"field": "section_no"})
        for field in ("start_time", "end_time"):
            if not isinstance(raw.get(field), str) or re.fullmatch(
                r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", raw[field]
            ) is None:
                raise _invalid("VALIDATION_ERROR", f"{field} 必须为 HH:MM", {"field": field})
        if raw["start_time"] >= raw["end_time"]:
            raise _invalid("VALIDATION_ERROR", "start_time 必须早于 end_time", {"field": "end_time"})
        seen.add(section_no)
        sections.append({"section_no": section_no, "start_time": raw["start_time"], "end_time": raw["end_time"]})
    return {"sections": sections}


def response_record(dto: dict[str, Any]) -> dict[str, Any]:
    """JSON 响应使用普通 Python 值；Decimal 保留两位小数字符串语义由调用方编码。"""
    return dict(dto)
