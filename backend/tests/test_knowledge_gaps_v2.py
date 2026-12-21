"""M4-B2 five exclusive gap classes and redacted, school-scoped cohorts."""
from __future__ import annotations

import importlib
import json
from datetime import datetime, timezone

import pytest

from app.core.clock import clock
from app.db.models import Conversation, EvalCandidate, Message, School, User


@pytest.fixture
def gap_data(db_session, monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 12, 1, 2, tzinfo=timezone.utc))
    for sid in (99011, 99012):
        db_session.add(School(id=sid, code=f"gap-{sid}", name=f"合成学校{sid}"))
    db_session.flush()
    user = User(username="gap-student-20260001", password_hash="!", display_name="测试姓名甲", school_id=99011, workspace_id=str(__import__('uuid').uuid4()))
    other = User(username="gap-other-20260002", password_hash="!", school_id=99012, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add_all([user, other]); db_session.flush()
    return db_session, user, other


def _pair(db, user, question, *, reason="NO_EVIDENCE", status="refused", snapshot=None, metrics=None,
          scope="campus", deleted=False, when=None):
    conversation = Conversation(user_id=user.id, scope=scope, deleted_at=datetime(2026, 12, 1) if deleted else None)
    db.add(conversation); db.flush()
    asked_at = when or datetime(2026, 12, 1, 0)
    db.add(Message(conversation_id=conversation.id, role="user", content=question, created_at=asked_at))
    db.flush()
    answer = Message(conversation_id=conversation.id, role="assistant", answer_status=status, reason_code=reason,
                     query_snapshot_json=json.dumps(snapshot or {}), latency_json=json.dumps(metrics or {}), created_at=asked_at)
    db.add(answer); db.flush()
    return answer


def test_gap_classes_are_exclusive_and_sum_to_all_groups(gap_data):
    module = importlib.import_module("app.admin.rag_metrics")
    db, user, _ = gap_data
    _pair(db, user, "相同归一问题", reason="SOURCE_UNAVAILABLE", snapshot={"requires_condition": True}, metrics={"raw_candidate_count": 3})
    _pair(db, user, "相同归一问题", reason="MISSING_SCOPE_CONDITION", metrics={"raw_candidate_count": 3})
    _pair(db, user, "相同归一问题", reason="NO_PUBLISHED_SOURCE", snapshot={"usable_version_ids": []})
    _pair(db, user, "相同归一问题", metrics={"retrieval_executed": True, "raw_candidate_count": 3, "retrieval_count": 0})
    _pair(db, user, "相同归一问题")
    result = module.knowledge_gaps(db)
    expected = {"config_or_system", "needs_profile", "missing_document", "candidate_but_refused", "legacy_unknown"}
    assert {row["category"] for row in result["items"]} == expected
    assert set(result["summary"]["buckets"]) == expected
    assert all(value == 1 for value in result["summary"]["buckets"].values())
    assert sum(result["summary"]["buckets"].values()) == result["summary"]["gap_count"] == 5
    assert len({row["gap_key"] for row in result["items"]}) == 5


def test_gap_window_school_live_scope_and_latest_representative(gap_data):
    module = importlib.import_module("app.admin.rag_metrics")
    db, user, other = gap_data
    _pair(db, user, "窗口内问题", reason="NO_PUBLISHED_SOURCE", when=datetime(2026, 11, 30, 16))
    latest = _pair(db, user, "窗口内问题", reason="NO_PUBLISHED_SOURCE", when=datetime(2026, 12, 1, 1))
    _pair(db, user, "窗口外问题", reason="NO_PUBLISHED_SOURCE", when=datetime(2026, 11, 30, 15, 59, 59))
    _pair(db, other, "别校问题", reason="NO_PUBLISHED_SOURCE")
    _pair(db, user, "私人问题", reason="NO_PUBLISHED_SOURCE", scope="personal")
    _pair(db, user, "已删问题", reason="NO_PUBLISHED_SOURCE", deleted=True)
    _pair(db, user, "暂存问题", reason="rag_pending")
    result = module.knowledge_gaps(db, days=1, school_id=99011)
    assert result["summary"]["gap_count"] == 1
    assert result["items"][0]["asked"] == 2
    assert result["items"][0]["refused"] == 2
    assert result["items"][0]["sample_message_id"] == latest.id
    assert result["items"][0]["question"] == "窗口内问题"


def test_gap_redacts_source_subject_and_links_candidate(gap_data):
    module = importlib.import_module("app.admin.rag_metrics")
    db, user, _ = gap_data
    answer = _pair(db, user, "我是测试姓名甲，邮箱 gap@example.test，电话 13812345678，怎么申请？", reason="NO_PUBLISHED_SOURCE")
    result = module.knowledge_gaps(db, school_id=99011)
    item = result["items"][0]
    assert all(raw not in item["question"] for raw in ("测试姓名甲", "gap@example.test", "13812345678"))
    candidate = EvalCandidate(school_id=99011, school_scope_id=99011, source_type="knowledge_gap", source_message_id=answer.id,
                              question_redacted=item["question"], normalized_question="合成归一", dedup_key="f" * 64)
    db.add(candidate); db.flush()
    assert module.knowledge_gaps(db, school_id=99011)["items"][0]["eval_candidate_id"] == candidate.id


def test_gap_missing_document_uses_raw_candidates_not_final_gate(gap_data):
    module = importlib.import_module("app.admin.rag_metrics")
    db, user, _ = gap_data
    _pair(db, user, "检索没有原始候选", metrics={"metrics_version": "m4b_v1", "retrieval_executed": True,
                                           "raw_candidate_count": 0, "retrieval_count": 0})
    _pair(db, user, "候选被门控拒绝", metrics={"metrics_version": "m4b_v1", "retrieval_executed": True,
                                          "raw_candidate_count": 2, "retrieval_count": 0})
    categories = {row["question"]: row["category"] for row in module.knowledge_gaps(db)["items"]}
    assert categories == {"检索没有原始候选": "missing_document", "候选被门控拒绝": "candidate_but_refused"}


def test_gap_limit_counts_returned_classes_and_does_not_leak_pending(gap_data):
    module = importlib.import_module("app.admin.rag_metrics")
    db, user, _ = gap_data
    _pair(db, user, "有效缺口", reason="NO_PUBLISHED_SOURCE")
    _pair(db, user, "另一个缺口", reason="NO_PUBLISHED_SOURCE")
    conversation = Conversation(user_id=user.id, scope="campus")
    db.add(conversation); db.flush()
    db.add(Message(conversation_id=conversation.id, role="rag_pending", content="PENDING-PRIVATE")); db.flush()
    result = module.knowledge_gaps(db, limit=1)
    assert len(result["items"]) == result["summary"]["gap_count"] == sum(result["summary"]["buckets"].values()) == 1
    assert "PENDING-PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize("days", [0, 91, -1, True])
def test_gap_days_validation(gap_data, days):
    module = importlib.import_module("app.admin.rag_metrics")
    from app.core.errors import AppError
    with pytest.raises(AppError) as failure:
        module.knowledge_gaps(gap_data[0], days=days)
    assert failure.value.status_code == 422


def test_gap_pairs_concurrent_turn_by_request_id(gap_data):
    module = importlib.import_module("app.admin.rag_metrics")
    db, user, _ = gap_data
    conversation = Conversation(user_id=user.id, scope="campus")
    db.add(conversation); db.flush()
    db.add(Message(conversation_id=conversation.id, role="user", request_id="turn-a", content="先请求但后完成的问题"))
    db.flush()
    db.add(Message(conversation_id=conversation.id, role="user", request_id="turn-b", content="另一个在途问题"))
    db.flush()
    db.add(Message(conversation_id=conversation.id, role="assistant", request_id="turn-a", answer_status="refused",
                   reason_code="NO_PUBLISHED_SOURCE", created_at=datetime(2026, 12, 1)))
    db.flush()
    result = module.knowledge_gaps(db, days=1)
    assert result["items"][0]["question"] == "先请求但后完成的问题"
