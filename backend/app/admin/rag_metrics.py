"""Scoped, dialect-independent RAG cohorts and redacted knowledge-gap summaries."""
from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.core.clock import clock, iso
from app.core.errors import invalid
from app.db.models import CitationClickLog, Conversation, EvalCandidate, Feedback, Message, MessageCitation, User

GAP_CATEGORIES = (
    "config_or_system", "needs_profile", "missing_document", "candidate_but_refused", "legacy_unknown",
)
DOWNVOTE_BUCKETS = ("incorrect", "outdated", "irrelevant", "other", "unknown")
TERMINAL_STATUSES = ("answered", "refused", "clarify", "error")
_CONFIG_REASONS = frozenset({
    "SCHOOL_KB_UNAVAILABLE", "SOURCE_UNAVAILABLE", "GENERATION_ERROR", "CITATION_MISSING", "CITATION_INVALID",
    "LOCAL_GATEWAY_REQUIRES_DESKTOP", "LOCAL_GATEWAY_NOT_ENABLED", "PROVIDER_UNAVAILABLE", "MODEL_UNAVAILABLE",
    "BYOK_NOT_CONFIGURED", "LLM_NOT_CONFIGURED", "USER_CANCELLED", "TIMEOUT", "INTERNAL_ERROR",
})


def _json_object(value: str | None) -> dict:
    try:
        parsed = json.loads(value or "{}")
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _validate_days(days: int | None, *, optional: bool = False) -> None:
    if optional and days is None:
        return
    if type(days) is not int or not 1 <= days <= 90:
        raise invalid("days 必须是 1 到 90 的整数")


def _window(days: int) -> tuple:
    today = clock.local_date()
    start = today - timedelta(days=days - 1)
    return start, today, clock.local_midnight(start).replace(tzinfo=None), clock.local_midnight(today + timedelta(days=1)).replace(tzinfo=None)


def _cohort(school_id: int | None = None):
    statement = select(Message.id).join(Conversation, Conversation.id == Message.conversation_id).join(User, User.id == Conversation.user_id).where(
        Conversation.context_mode == "legacy", Conversation.scope == "campus", Conversation.deleted_at.is_(None), Message.role == "assistant",
        Message.reason_code != "rag_pending",
        Message.answer_status.in_((*TERMINAL_STATUSES, "cancelled")),
    )
    if school_id is not None:
        statement = statement.where(User.school_id == school_id)
    return statement


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _count(value) -> bool:
    return type(value) is int and value >= 0


def _aggregate(rows: list[dict], feedback: list, citations: list, clicks: set[int]) -> dict:
    core = [row for row in rows if row["answer_status"] in TERMINAL_STATUSES]
    ids = {row["id"] for row in core}
    rag = [row for row in core if not row["split"] and row["reason_code"] != "LOCAL_GATEWAY_REQUIRES_DESKTOP"]
    statuses = Counter(row["answer_status"] for row in core)
    rag_statuses = Counter(row["answer_status"] for row in rag)
    executed = [row for row in rag if row["metrics"].get("retrieval_executed") is True and _count(row["metrics"].get("retrieval_count"))]
    retrieval_empty = sum(row["metrics"]["retrieval_count"] == 0 for row in executed)
    unknown = sum(type(row["metrics"].get("retrieval_executed")) is not bool or (
        row["metrics"].get("retrieval_executed") is True and not _count(row["metrics"].get("retrieval_count"))) for row in rag)
    latency = []
    split_count = 0
    for row in core:
        if row["split"]:
            split_count += 1
            continue
        value = row["metrics"].get("total_ms")
        if type(value) in (int, float) and math.isfinite(value) and value >= 0:
            latency.append(value)
    latency.sort()
    eligible_feedback = [row for row in feedback if row.message_id in ids and row.rating in ("up", "down")]
    downs = [row for row in eligible_feedback if row.rating == "down"]
    bucket_counts = Counter(row.issue_type if row.issue_type in DOWNVOTE_BUCKETS else "unknown" for row in downs)
    eligible_citations = {row.id for row in citations if row.message_id in ids}
    opened = len(eligible_citations & clicks)
    return {
        "qa_total": len(core), "rag_attempts": len(rag),
        "answered_count": statuses["answered"], "refused_count": statuses["refused"],
        "clarify_count": statuses["clarify"], "error_count": statuses["error"],
        "cancelled_count": sum(row["answer_status"] == "cancelled" for row in rows),
        "refusal_rate": _ratio(rag_statuses["refused"], sum(rag_statuses[key] for key in ("answered", "refused", "clarify"))),
        "retrieval_empty_rate": _ratio(retrieval_empty, len(executed)),
        "retrieval_executed_count": len(executed), "retrieval_empty_count": retrieval_empty,
        "retrieval_unknown_count": unknown,
        "downvote_rate": _ratio(len(downs), len(eligible_feedback)),
        "downvote_count": len(downs), "feedback_count": len(eligible_feedback),
        "downvote_buckets": {key: {"count": bucket_counts[key], "rate": _ratio(bucket_counts[key], len(downs))} for key in DOWNVOTE_BUCKETS},
        "citation_open_rate": _ratio(opened, len(eligible_citations)),
        "citation_count": len(eligible_citations), "citation_open_count": opened,
        "p95_latency_ms": latency[math.ceil(0.95 * len(latency)) - 1] if latency else None,
        "p95_sample_count": len(latency), "p95_split_excluded_count": split_count,
        "p95_missing_count": len(core) - split_count - len(latency),
    }


def rag_metrics(db: Session, days: int = 14, school_id: int | None = None) -> dict:
    """Query independently scoped answer/feedback/citation cohorts to avoid JOIN multiplication."""
    _validate_days(days)
    start, today, since, until = _window(days)
    cohort = _cohort(school_id).where(Message.created_at >= since, Message.created_at < until)
    columns = (Message.id, Message.answer_status, Message.reason_code, Message.latency_json, Message.config_snapshot_json, Message.created_at)
    raw_rows = db.execute(select(*columns).where(Message.id.in_(cohort)).order_by(Message.created_at, Message.id)).all()
    rows = []
    for row in raw_rows:
        metrics, config = _json_object(row.latency_json), _json_object(row.config_snapshot_json)
        rows.append({"id": row.id, "answer_status": row.answer_status, "reason_code": row.reason_code,
                     "date": clock.local_date(row.created_at).isoformat(), "metrics": metrics,
                     "split": metrics.get("split") is True or config.get("provider") == "local_gateway"})
    as_of = clock.now().replace(tzinfo=None)
    feedback = db.execute(select(Feedback.message_id, Feedback.rating, Feedback.issue_type).where(
        Feedback.message_id.in_(cohort), Feedback.created_at <= as_of,
    )).all()
    citations = db.execute(select(MessageCitation.id, MessageCitation.message_id).where(MessageCitation.message_id.in_(cohort))).all()
    # Only the actual answer owner can contribute an authorized open, even if a corrupt legacy click exists.
    clicks = set(db.scalars(select(CitationClickLog.citation_id).join(MessageCitation, MessageCitation.id == CitationClickLog.citation_id)
        .join(Message, Message.id == MessageCitation.message_id).join(Conversation, Conversation.id == Message.conversation_id).where(
            Message.id.in_(cohort), CitationClickLog.answer_message_id == Message.id,
            CitationClickLog.user_id == Conversation.user_id, CitationClickLog.clicked_at <= as_of,
        )))
    series = []
    for offset in range(days):
        date_string = (start + timedelta(days=offset)).isoformat()
        series.append({"date": date_string, **_aggregate([row for row in rows if row["date"] == date_string], feedback, citations, clicks)})
    definitions = {
        "qa_total": "live campus assistant 终态 answered/refused/clarify/error，按回答完成时的上海自然日统计；cancelled 单列。",
        "rag_attempts": "qa_total 中排除 split/local_gateway 的校园 RAG 尝试；早期资料/配置拒答仍是尝试。",
        "refusal_rate": "非分体 RAG 中 refused / (answered + refused + clarify)，error/cancelled 不入分母；分母 0 为 null。",
        "retrieval_empty_rate": "明确 retrieval_executed=true 且 retrieval_count 为可靠非负整数的非分体 RAG 中 retrieval_count=0 的比例；未知遥测不补 0。",
        "downvote_rate": "按回答 cohort 取截至 as_of 的当前 Feedback，down/(up+down)，不按反馈发生日分桶；分母 0 为 null。",
        "downvote_buckets": "incorrect/outdated/irrelevant/other/unknown 五桶；count 为点踩数，rate 为该桶/downvote_count。",
        "citation_open_rate": "来源核验打开率（点击引用打开来源抽屉代理，无曝光分母）：回答 cohort 的 distinct 已打开 citation / distinct 已签发 citation；禁止列表预取。",
        "p95_latency_ms": "非分体有效有限非负 total_ms 的 nearest-rank：升序第 ceil(0.95*n) 项；缺数/null/负数/非数值排除。",
        "school_attribution": "current_user_school：先按会话用户当前学校过滤，换校会重分配历史归属；不回填默认学校。",
    }
    reasons = Counter(row["reason_code"] or "UNKNOWN" for row in rows if row["answer_status"] in TERMINAL_STATUSES)
    return {
        "window": {"days": days, "timezone": "Asia/Shanghai", "start": start.isoformat(), "end": today.isoformat()},
        "days": days, "timezone": "Asia/Shanghai", "school_id": school_id,
        "school_attribution": "current_user_school", "as_of": iso(clock.now()),
        "summary": _aggregate(rows, feedback, citations, clicks), "series": series, "daily": series,
        "reason_codes": [{"code": code, "count": count} for code, count in sorted(reasons.items(), key=lambda item: (-item[1], item[0]))],
        "definitions": definitions, "degraded": False,
    }


def _gap_category(reason: str, snapshot: dict, metrics: dict, answer_status: str) -> str:
    if reason in _CONFIG_REASONS or snapshot.get("school_kb_unavailable") is True or answer_status == "error":
        return "config_or_system"
    if reason == "MISSING_SCOPE_CONDITION" or snapshot.get("requires_condition") is True:
        return "needs_profile"
    raw = metrics.get("raw_candidate_count")
    if reason == "NO_PUBLISHED_SOURCE" and not snapshot.get("usable_version_ids"):
        return "missing_document"
    if metrics.get("retrieval_executed") is True and _count(raw) and raw == 0:
        return "missing_document"
    if (_count(raw) and raw > 0) or snapshot.get("usable_version_ids"):
        return "candidate_but_refused"
    return "legacy_unknown"


def knowledge_gaps(db: Session, *, limit: int = 50, days: int | None = None, school_id: int | None = None) -> dict:
    """Return exclusive (school, redacted normalized question, category) groups."""
    from app.admin.eval_candidates import normalize_question, redaction_v1

    _validate_days(days, optional=True)
    cohort = _cohort(school_id)
    if days is not None:
        _, _, since, until = _window(days)
        cohort = cohort.where(Message.created_at >= since, Message.created_at < until)
    # Correlated predecessor is unbounded by date so a question just before midnight
    # can still be paired with its completed answer inside the selected window.
    prompt = aliased(Message)
    preceding = select(prompt.id).where(prompt.conversation_id == Message.conversation_id, prompt.role == "user", prompt.id < Message.id).order_by(prompt.id.desc()).limit(1).correlate(Message).scalar_subquery()
    matching = select(prompt.id).where(prompt.conversation_id == Message.conversation_id, prompt.role == "user",
        Message.request_id != "", prompt.request_id == Message.request_id, prompt.id < Message.id).order_by(prompt.id.desc()).limit(1).correlate(Message).scalar_subquery()
    answered = db.execute(select(Message.id, Message.answer_status, Message.reason_code, Message.query_snapshot_json,
        Message.latency_json, Message.created_at, func.coalesce(matching, preceding).label("prompt_id"), User)
        .join(Conversation, Conversation.id == Message.conversation_id).join(User, User.id == Conversation.user_id)
        .where(Message.id.in_(cohort)).order_by(Message.created_at, Message.id)).all()
    prompt_ids = {row.prompt_id for row in answered if row.prompt_id is not None}
    prompts = dict(db.execute(select(Message.id, Message.content).where(Message.id.in_(prompt_ids))).all()) if prompt_ids else {}
    asked_counts: Counter = Counter()
    groups = {}
    for row in answered:
        source_user = row.User
        question = redaction_v1(prompts.get(row.prompt_id, ""), source_user=source_user).strip()
        key = normalize_question(question)
        if not key:
            continue
        scope_id = source_user.school_id or 0
        asked_counts[(scope_id, key)] += 1
        if row.answer_status not in ("refused", "clarify", "error"):
            continue
        category = _gap_category(row.reason_code or "", _json_object(row.query_snapshot_json), _json_object(row.latency_json), row.answer_status)
        group_key = (scope_id, key, category)
        item = groups.get(group_key)
        if item is None:
            item = {"question": question[:160], "refused": 0, "clarify": 0, "last_asked": row.created_at,
                    "category": category, "sample_message_id": row.id, "reasons": Counter(), "ids": [],
                    "gap_key": hashlib.sha256(f"{scope_id}\0{key}\0{category}".encode()).hexdigest()[:32]}
            groups[group_key] = item
        item["refused"] += 1
        item["clarify"] += row.answer_status == "clarify"
        item["reasons"][row.reason_code or "UNKNOWN"] += 1
        item["ids"].append(row.id)
        if (row.created_at, row.id) >= (item["last_asked"], item["sample_message_id"]):
            item.update(question=question[:160], last_asked=row.created_at, sample_message_id=row.id)
    candidate_stmt = select(EvalCandidate.id, EvalCandidate.source_message_id, EvalCandidate.school_scope_id,
                            EvalCandidate.normalized_question, EvalCandidate.source_ref).where(EvalCandidate.status != "retracted")
    if school_id is not None:
        candidate_stmt = candidate_stmt.where(EvalCandidate.school_scope_id == school_id)
    grouped_message_ids = {mid for item in groups.values() for mid in item["ids"]}
    if grouped_message_ids:
        # Source pointers are the canonical association. A gap_key source_ref additionally
        # survives an explicitly selected representative changing on later queries.
        from sqlalchemy import or_
        candidate_stmt = candidate_stmt.where(or_(EvalCandidate.source_message_id.in_(grouped_message_ids),
            EvalCandidate.source_ref.in_([item["gap_key"] for item in groups.values()])))
        candidates = list(db.execute(candidate_stmt.order_by(EvalCandidate.id.desc())))
    else:
        candidates = []
    suggestions = {
        "config_or_system": "核查知识库开通、来源状态与模型配置，不计为待补文档。",
        "needs_profile": "引导用户补全年级、院系等适用条件。",
        "missing_document": "补充或发布覆盖此问题的校园资料。",
        "candidate_but_refused": "核查切块、检索、重排门控与回答生成。",
        "legacy_unknown": "历史遥测不足，人工核查后再判定缺口。",
    }
    items = []
    for (scope_id, key, _), item in groups.items():
        match = next((candidate.id for candidate in candidates if candidate.school_scope_id == scope_id and (
            candidate.source_message_id in item["ids"] or candidate.source_ref == item["gap_key"])), None)
        reason = sorted(item["reasons"].items(), key=lambda pair: (-pair[1], pair[0]))[0][0]
        items.append({"question": item["question"], "asked": asked_counts[(scope_id, key)], "refused": item["refused"],
                      "clarify": item["clarify"], "last_asked": iso(item["last_asked"]), "reason_code": reason,
                      "suggestion": suggestions[item["category"]], "category": item["category"],
                      "gap_key": item["gap_key"], "sample_message_id": item["sample_message_id"], "eval_candidate_id": match})
    items.sort(key=lambda row: (-row["refused"], -row["asked"], row["gap_key"]))
    items = items[:min(max(int(limit), 1), 100)]
    buckets = {category: sum(item["category"] == category for item in items) for category in GAP_CATEGORIES}
    return {"items": items, "summary": {"gap_count": len(items), "refused_total": sum(row["refused"] for row in items),
        "scope": "campus", "note": "按当前学校归属先过滤；按脱敏问题与互斥类别聚合，五桶之和等于 gap_count。",
        "days": days, "school_id": school_id, "school_attribution": "current_user_school", "buckets": buckets,
        **{f"{key}_count": value for key, value in buckets.items()}}}
