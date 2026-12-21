"""M4-B2 citation opens and telemetry against synthetic SQLite fixtures."""
from __future__ import annotations

import base64
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from tests.owner_support import Actor
from app.auth.service import hash_password
from app.conversations import service as conversations
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.db.models import (CitationClickLog, Conversation, Document, DocumentChunk,
                           DocumentVersion, Message, MessageCitation, School, User, UserLlmSetting)
from app.knowledge import service as knowledge
from app.rag import retrieval
from app.rag.embedding import provider

TEXT = "学籍登记须在截止日前完成。"
PASSWORD = "m4b2-synthetic-citation-password"


@pytest.fixture
def scene(db_session):
    users = [User(username=f"m4b2-click-{name}", password_hash=hash_password(PASSWORD),
                  role="student", school_id=3442, workspace_id=str(__import__('uuid').uuid4())) for name in ("owner", "other")]
    db_session.add_all(users)
    db_session.flush()
    owner, other = users
    conversation = Conversation(user_id=owner.id, scope="campus")
    document = Document(title="合成登记规则", scope="campus", school_id=3442, status="active")
    db_session.add_all([conversation, document]); db_session.flush()
    version = DocumentVersion(document_id=document.id, version_no=1, status="published",
                              build_state="ready", publisher="合成发布者")
    message = Message(conversation_id=conversation.id, role="assistant", request_id="history",
                      content="登记 [1]", answer_status="answered", reason_code="OK")
    db_session.add_all([version, message]); db_session.flush()
    chunk = DocumentChunk(version_id=version.id, chunk_index=0, content=TEXT,
                          embedding_json=json.dumps(provider.embed([TEXT])[0]))
    db_session.add(chunk); db_session.flush()
    citation = MessageCitation(message_id=message.id, citation_no=1, chunk_id=chunk.id,
        version_id=version.id, quote_snapshot=TEXT, title_snapshot=document.title,
        publisher_snapshot=version.publisher, version_no_snapshot=1, scope_snapshot="campus")
    db_session.add(citation); db_session.commit()
    actor = Actor(owner.id, "student", 0, "active", owner.username, "", "", "", 3442)
    return SimpleNamespace(owner=owner, other=other, actor=actor, conversation=conversation,
                           document=document, version=version, chunk=chunk, citation=citation)


def _metrics(db, message_id):
    db.expire_all()
    return json.loads(db.get(Message, message_id).latency_json)


def _assert_metrics(metrics, *, executed, count, reason=None):
    assert metrics["metrics_version"] == "m4b_v1"
    assert metrics["school_id"] == 3442
    assert metrics["retrieval_executed"] is executed
    assert metrics["retrieval_count"] == count
    assert isinstance(metrics["raw_candidate_count"], int)
    assert "top1_rerank" in metrics
    assert metrics["input_tokens"] is None
    assert metrics["output_tokens"] is None
    assert metrics["total_tokens"] is None
    if reason is not None:
        assert metrics["gate_reason"] == reason


def test_http_source_open_is_deduplicated_and_listing_does_not_count(client, db_session, scene):
    login = __import__('tests.owner_support', fromlist=['launch_response']).launch_response(client, scene.owner.username)
    assert login.status_code == 200
    for _ in range(2):
        assert client.get(f"/api/v1/conversations/{scene.conversation.id}/messages").status_code == 200
    assert db_session.scalar(select(func.count()).select_from(CitationClickLog)) == 0
    for _ in range(2):
        response = client.get(f"/api/v1/sources/{scene.citation.id}")
        assert response.status_code == 200 and response.json()["accessible"] is True
    db_session.expire_all()
    opens = db_session.scalars(select(CitationClickLog)).all()
    assert len(opens) == 1
    assert (opens[0].user_id, opens[0].citation_id, opens[0].answer_message_id) == (
        scene.owner.id, scene.citation.id, scene.citation.message_id)


@pytest.mark.parametrize("blocked", ["other_user", "deleted_conversation", "pending", "other_school"])
def test_inaccessible_source_has_no_click_or_quote(db_session, scene, blocked):
    actor = scene.actor
    if blocked == "other_user":
        actor = Actor(scene.other.id, "student", 0, "active", scene.other.username, "", "", "", 3442)
    elif blocked == "deleted_conversation":
        scene.conversation.deleted_at = datetime(2026, 12, 1)
    elif blocked == "pending":
        db_session.get(Message, scene.citation.message_id).role = "rag_pending"
    else:
        db_session.add(School(id=999999, code="SYNTHETIC-OTHER", name="Other synthetic school"))
        db_session.flush()
        scene.document.school_id = 999999
    db_session.commit()
    with pytest.raises(AppError) as error:
        knowledge.get_source(actor, db_session, scene.citation.id)
    assert error.value.status_code == 404
    assert db_session.scalar(select(func.count()).select_from(CitationClickLog)) == 0


@pytest.mark.parametrize("blocked", ["withdrawn", "deleted", "personal"])
def test_nonusable_or_personal_source_never_enters_campus_ctr(db_session, scene, blocked):
    if blocked == "withdrawn":
        scene.version.status = "withdrawn"
    elif blocked == "deleted":
        scene.document.status = "deleted"
    else:
        scene.document.scope, scene.document.owner_id = "personal", scene.owner.id
        scene.conversation.scope, scene.version.status = "personal", "ready"
    db_session.commit()
    knowledge.get_source(scene.actor, db_session, scene.citation.id)
    assert db_session.scalar(select(func.count()).select_from(CitationClickLog)) == 0


def test_sync_retrieval_success_and_no_evidence_preserve_complete_metrics(db_session, scene):
    result = conversations.send_message(scene.actor, db_session, scene.conversation.id, TEXT, "m4b2-sync-success")
    metrics = _metrics(db_session, result["assistant"]["id"])
    _assert_metrics(metrics, executed=True, count=1)
    assert metrics["provider"] == "mock"
    assert metrics["model_name"] == "mock-extractive-v1"
    assert metrics["raw_candidate_count"] >= 1
    refused = conversations.send_message(scene.actor, db_session, scene.conversation.id,
                                         "食堂菜单和周末电影是什么", "m4b2-sync-empty")
    assert refused["assistant"]["reason_code"] == "NO_EVIDENCE"
    metrics = _metrics(db_session, refused["assistant"]["id"])
    _assert_metrics(metrics, executed=True, count=0)
    assert metrics["raw_candidate_count"] == 1


def test_early_refusal_and_explicit_cancellation_have_null_usage(db_session, scene):
    scene.version.status = "withdrawn"; db_session.commit()
    refused = conversations.send_message(scene.actor, db_session, scene.conversation.id, TEXT, "m4b2-early-refusal")
    _assert_metrics(_metrics(db_session, refused["assistant"]["id"]), executed=False, count=0,
                    reason="NO_PUBLISHED_SOURCE")
    cancelled = conversations.cancel_message(scene.actor, db_session, scene.conversation.id, "m4b2-cancelled")
    _assert_metrics(_metrics(db_session, cancelled["assistant"]["id"]), executed=False, count=0,
                    reason="USER_CANCELLED")


def test_generation_failure_keeps_retrieval_and_actual_model(db_session, scene, monkeypatch):
    def broken(*args, **kwargs):
        raise AppError("GENERATION_ERROR", "synthetic failure", 502)
    monkeypatch.setattr(conversations, "build_answer", broken)
    result = conversations.send_message(scene.actor, db_session, scene.conversation.id, TEXT, "m4b2-generation-failure")
    assert result["assistant"]["answer_status"] == "error"
    metrics = _metrics(db_session, result["assistant"]["id"])
    _assert_metrics(metrics, executed=True, count=1)
    assert metrics["model_name"] == "mock-extractive-v1"


def test_stream_success_and_disconnect_persist_telemetry(db_session, scene):
    events = list(conversations.stream_message(scene.actor, db_session, scene.conversation.id, TEXT, "m4b2-stream"))
    assert events[-1].startswith("event: done\n")
    row = db_session.scalar(select(Message).where(Message.request_id == "m4b2-stream", Message.role == "assistant"))
    _assert_metrics(_metrics(db_session, row.id), executed=True, count=1)
    stream = conversations.stream_message(scene.actor, db_session, scene.conversation.id, TEXT, "m4b2-disconnect")
    next(stream)
    stream.close()
    row = db_session.scalar(select(Message).where(Message.request_id == "m4b2-disconnect", Message.role == "assistant"))
    assert row is not None and row.answer_status == "cancelled"
    _assert_metrics(_metrics(db_session, row.id), executed=False, count=0, reason="USER_CANCELLED")


def test_split_persists_prepare_metrics_and_excludes_end_to_end_latency(db_session, scene, monkeypatch):
    monkeypatch.setattr(settings, "llm_key_master_secret", "v1:" + base64.b64encode(b"x" * 32).decode())
    db_session.add(UserLlmSetting(user_id=scene.owner.id, mode="local_gateway", model_name="synthetic-local-model"))
    db_session.commit()
    prepared = conversations.prepare_retrieval(scene.actor, db_session, scene.conversation.id, TEXT, "m4b2-split")
    assert prepared["status"] == "ready"
    result = conversations.commit_local_answer(scene.actor, db_session, scene.conversation.id,
                                               prepared["retrieval_ticket"], "登记 [1]")
    metrics = _metrics(db_session, result["assistant"]["id"])
    _assert_metrics(metrics, executed=True, count=1)
    assert metrics["split"] is True and metrics["total_ms"] is None
    assert metrics["provider"] == "local_gateway"
    assert metrics["model_name"] == "synthetic-local-model"


def test_empty_retrieval_returns_metrics_before_every_gate(db_session, scene):
    metrics = {}
    result = retrieval.retrieve(db_session, "unrelated synthetic subject", [scene.version.id], metrics=metrics)
    assert result == []
    assert metrics["retrieval_executed"] is True
    assert metrics["raw_candidate_count"] == 1
    assert metrics["retrieval_count"] == 0
    assert metrics["gate_reason"]


def test_stream_error_is_saved_even_when_client_closes_on_error_event(db_session, scene, monkeypatch):
    def broken(*args, **kwargs):
        raise AppError("GENERATION_ERROR", "synthetic provider fault", 502)
    monkeypatch.setattr(conversations.MockLLMProvider, "generate_stream", broken)
    stream = conversations.stream_message(scene.actor, db_session, scene.conversation.id, TEXT, "m4b2-error-close")
    for event in stream:
        if event.startswith("event: error\n"):
            break
    stream.close()
    row = db_session.scalar(select(Message).where(Message.request_id == "m4b2-error-close", Message.role == "assistant"))
    assert row is not None and row.answer_status == "error"
    _assert_metrics(_metrics(db_session, row.id), executed=True, count=1)


def test_fresh_stream_error_is_not_reported_as_an_idempotent_replay(db_session, scene, monkeypatch):
    def broken(*args, **kwargs):
        raise AppError("GENERATION_ERROR", "synthetic provider fault", 502)
    monkeypatch.setattr(conversations.MockLLMProvider, "generate_stream", broken)
    events = list(conversations.stream_message(scene.actor, db_session, scene.conversation.id, TEXT, "m4b2-error-first"))
    done = json.loads(events[-1].split("data: ", 1)[1])
    assert done["replayed"] is False
    replay = list(conversations.stream_message(scene.actor, db_session, scene.conversation.id, TEXT, "m4b2-error-first"))
    assert json.loads(replay[0].split("data: ", 1)[1])["replayed"] is True


def test_retrieval_failure_keeps_execution_flag_and_no_fake_candidates(db_session, scene, monkeypatch):
    def broken():
        raise AppError("EMBEDDING_ERROR", "synthetic embedding fault", 502)
    monkeypatch.setattr(retrieval, "get_embedding_provider", broken)
    result = conversations.send_message(scene.actor, db_session, scene.conversation.id, TEXT, "m4b2-embed-fail")
    assert result["assistant"]["answer_status"] == "error"
    metrics = _metrics(db_session, result["assistant"]["id"])
    _assert_metrics(metrics, executed=True, count=0)
    assert metrics["raw_candidate_count"] == 0


def test_source_open_refreshes_live_state_after_user_write_guard(db_session, scene, monkeypatch):
    from app.core import db_locks
    original_guard = db_locks.enter_user_write_tx
    def privacy_wins(db, user_id):
        with SessionLocal() as other:
            conversation = other.get(Conversation, scene.conversation.id)
            conversation.deleted_at = datetime(2026, 12, 1)
            other.commit()
        original_guard(db, user_id)
    monkeypatch.setattr(db_locks, "enter_user_write_tx", privacy_wins)
    # Keep the previously loaded object stale: validation must refresh after lock.
    assert scene.conversation.deleted_at is None
    with pytest.raises(AppError) as error:
        knowledge.get_source(scene.actor, db_session, scene.citation.id)
    assert error.value.status_code == 404
    assert db_session.scalar(select(func.count()).select_from(CitationClickLog)) == 0


@pytest.mark.parametrize("failure", ["embedding", "ticket"])
def test_split_prepare_failure_persists_terminal_metrics(db_session, scene, monkeypatch, failure):
    monkeypatch.setattr(settings, "llm_key_master_secret", "v1:" + base64.b64encode(b"x" * 32).decode())
    db_session.add(UserLlmSetting(user_id=scene.owner.id, mode="local_gateway", model_name="synthetic-local-model"))
    db_session.commit()
    def broken(*args, **kwargs):
        raise AppError("EMBEDDING_ERROR" if failure == "embedding" else "TICKET_TOO_LARGE", "synthetic failure", 503)
    if failure == "embedding":
        monkeypatch.setattr(retrieval, "get_embedding_provider", broken)
    else:
        monkeypatch.setattr(conversations.tickets, "issue", broken)
    with pytest.raises(AppError):
        conversations.prepare_retrieval(scene.actor, db_session, scene.conversation.id, TEXT, "m4b2-split-failure")
    row = db_session.scalar(select(Message).where(Message.request_id == "m4b2-split-failure", Message.role == "assistant"))
    assert row is not None and row.answer_status == "error"
    metrics = _metrics(db_session, row.id)
    _assert_metrics(metrics, executed=True, count=0 if failure == "embedding" else 1)
    assert metrics["split"] is True and metrics["total_ms"] is None


@pytest.mark.parametrize("blocked", ["school_inactive", "kb_off", "profile"])
def test_source_open_rechecks_current_campus_applicability(db_session, scene, blocked):
    if blocked == "profile":
        scene.version.departments_json = '["other department"]'
    else:
        school = db_session.get(School, 3442)
        if blocked == "school_inactive":
            school.is_active = False
        else:
            school.has_campus_kb = False
    db_session.commit()
    with pytest.raises(AppError) as error:
        knowledge.get_source(scene.actor, db_session, scene.citation.id)
    assert error.value.status_code == 404
    assert db_session.scalar(select(func.count()).select_from(CitationClickLog)) == 0


def test_local_gateway_explicit_cancel_is_excluded_from_server_latency(db_session, scene, monkeypatch):
    monkeypatch.setattr(settings, "llm_key_master_secret", "v1:" + base64.b64encode(b"x" * 32).decode())
    db_session.add(UserLlmSetting(user_id=scene.owner.id, mode="local_gateway", model_name="synthetic-local-model"))
    db_session.commit()
    ready = conversations.prepare_retrieval(scene.actor, db_session, scene.conversation.id, TEXT, "m4b2-split-cancel")
    assert ready["status"] == "ready"
    result = conversations.cancel_message(scene.actor, db_session, scene.conversation.id, "m4b2-split-cancel")
    metrics = _metrics(db_session, result["assistant"]["id"])
    assert metrics["split"] is True and metrics["total_ms"] is None
    assert metrics["provider"] == "local_gateway"
    assert metrics["model_name"] == "synthetic-local-model"
    assert metrics["gate_reason"] == "USER_CANCELLED"
