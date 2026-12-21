"""M4-B2 metrics: isolated synthetic cohorts, arithmetic and public route guards."""
from __future__ import annotations

import importlib
import json
from datetime import datetime, timezone

import pytest

from app.core.clock import clock
from app.db.models import (
    CitationClickLog, Conversation, Document, DocumentChunk, DocumentVersion,
    Feedback, Message, MessageCitation, School, User,
)


@pytest.fixture
def metrics_data(db_session, monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 12, 1, 2, tzinfo=timezone.utc))
    for sid in (99001, 99002):
        db_session.add(School(id=sid, code=f"m4b-{sid}", name=f"合成学校{sid}"))
    db_session.flush()
    user = User(username="metrics-synthetic", password_hash="!", school_id=99001, workspace_id=str(__import__('uuid').uuid4()))
    other = User(username="metrics-other", password_hash="!", school_id=99002, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add_all([user, other]); db_session.flush()
    return db_session, user, other


def _answer(db, user, *, status="answered", metrics=None, when=None, scope="campus", deleted=False, role="assistant", reason="OK"):
    conversation = Conversation(user_id=user.id, scope=scope,
                                deleted_at=datetime(2026, 12, 1) if deleted else None)
    db.add(conversation); db.flush()
    message = Message(conversation_id=conversation.id, role=role, answer_status=status,
                      created_at=when or datetime(2026, 12, 1, 0), reason_code=reason,
                      latency_json=json.dumps(metrics or {}))
    db.add(message); db.flush()
    return message


def _citations(db, user, message, count):
    document = Document(title="合成指标资料", scope="campus", school_id=user.school_id)
    db.add(document); db.flush()
    version = DocumentVersion(document_id=document.id, version_no=1, status="published")
    db.add(version); db.flush()
    chunk = DocumentChunk(version_id=version.id, chunk_index=0, content="合成段落")
    db.add(chunk); db.flush()
    result = []
    for n in range(1, count + 1):
        citation = MessageCitation(message_id=message.id, citation_no=n, chunk_id=chunk.id, version_id=version.id)
        db.add(citation); db.flush(); result.append(citation)
    return result


def test_metrics_empty_window_has_fourteen_days_and_null_rates(metrics_data):
    module = importlib.import_module("app.admin.rag_metrics")
    db, _, _ = metrics_data
    result = module.rag_metrics(db)
    assert result["window"] == {"days": 14, "timezone": "Asia/Shanghai", "start": "2026-11-18", "end": "2026-12-01"}
    assert len(result["series"]) == 14
    assert result["summary"]["qa_total"] == 0
    for key in ("refusal_rate", "retrieval_empty_rate", "downvote_rate", "citation_open_rate", "p95_latency_ms"):
        assert result["summary"][key] is None
        assert all(day[key] is None for day in result["series"])
    assert set(result["summary"]["downvote_buckets"]) == {"incorrect", "outdated", "irrelevant", "other", "unknown"}
    assert "无曝光分母" in result["definitions"]["citation_open_rate"]


def test_metrics_counts_cohort_once_and_excludes_split_from_p95(metrics_data):
    module = importlib.import_module("app.admin.rag_metrics")
    db, user, other = metrics_data
    messages = []
    for status, latency, executed, count in (("answered", 10, True, 2), ("refused", 20, True, 0),
                                            ("clarify", 30, False, 0), ("error", 40, True, 0)):
        messages.append(_answer(db, user, status=status, metrics={"metrics_version": "m4b_v1", "total_ms": latency,
                                "retrieval_executed": executed, "retrieval_count": count}))
    _answer(db, user, metrics={"split": True, "total_ms": 999999, "retrieval_executed": True, "retrieval_count": 2})
    for kwargs in ({"scope": "personal"}, {"scope": "study"}, {"deleted": True}, {"role": "rag_pending"},
                   {"reason": "rag_pending"},
                   {"when": datetime(2026, 11, 17, 15, 59, 59)}):
        _answer(db, user, **kwargs)
    _answer(db, other)
    for message, rating, issue in ((messages[0], "down", "incorrect"), (messages[1], "down", ""), (messages[2], "up", "")):
        db.add(Feedback(message_id=message.id, user_id=user.id, rating=rating, issue_type=issue,
                        created_at=datetime(2026, 12, 1, 1)))
    citations = _citations(db, user, messages[0], 3)
    db.add(CitationClickLog(citation_id=citations[0].id, answer_message_id=messages[0].id, user_id=user.id,
                           clicked_at=datetime(2026, 12, 1, 1)))
    db.flush()
    result = module.rag_metrics(db, school_id=99001)
    summary = result["summary"]
    assert summary["qa_total"] == 5
    assert summary["rag_attempts"] == 4
    assert summary["refusal_rate"] == pytest.approx(1 / 3)
    assert summary["retrieval_empty_rate"] == pytest.approx(2 / 3)
    assert summary["downvote_rate"] == pytest.approx(2 / 3)
    assert summary["citation_open_rate"] == pytest.approx(1 / 3)
    assert summary["p95_latency_ms"] == 40
    assert summary["p95_sample_count"] == 4
    assert summary["p95_split_excluded_count"] == 1
    assert summary["downvote_buckets"]["incorrect"]["count"] == 1
    assert summary["downvote_buckets"]["unknown"]["count"] == 1
    assert result["school_attribution"] == "current_user_school"


def test_metrics_shanghai_midnight_and_nearest_rank(metrics_data):
    module = importlib.import_module("app.admin.rag_metrics")
    db, user, _ = metrics_data
    for n in range(1, 21):
        _answer(db, user, metrics={"total_ms": n * 10}, when=datetime(2026, 11, 30, 16))
    _answer(db, user, metrics={"total_ms": 99999}, when=datetime(2026, 11, 30, 15, 59, 59))
    result = module.rag_metrics(db, days=1)
    assert result["summary"]["qa_total"] == 20
    assert result["summary"]["p95_latency_ms"] == 190
    assert result["series"][0]["date"] == "2026-12-01"


@pytest.mark.parametrize("bad", [True, -1, "12", float("nan"), float("inf"), None])
def test_metrics_invalid_latency_and_unknown_retrieval_are_not_zero_filled(metrics_data, bad):
    module = importlib.import_module("app.admin.rag_metrics")
    db, user, _ = metrics_data
    _answer(db, user, metrics={"total_ms": bad})
    summary = module.rag_metrics(db, days=1)["summary"]
    assert summary["qa_total"] == 1
    assert summary["p95_latency_ms"] is None
    assert summary["p95_sample_count"] == 0
    assert summary["retrieval_empty_rate"] is None
    assert summary["retrieval_unknown_count"] == 1


@pytest.mark.parametrize("days", [0, 91, -1, True])
def test_metrics_days_validation(metrics_data, days):
    module = importlib.import_module("app.admin.rag_metrics")
    from app.core.errors import AppError
    with pytest.raises(AppError) as failure:
        module.rag_metrics(metrics_data[0], days=days)
    assert failure.value.status_code == 422


def test_metrics_cancelled_not_in_core_rates(metrics_data):
    module = importlib.import_module("app.admin.rag_metrics")
    db, user, _ = metrics_data
    _answer(db, user, status="cancelled", metrics={"total_ms": 1})
    summary = module.rag_metrics(db, days=1)["summary"]
    assert summary["qa_total"] == 0
    assert summary["cancelled_count"] == 1
    assert summary["p95_latency_ms"] is None
