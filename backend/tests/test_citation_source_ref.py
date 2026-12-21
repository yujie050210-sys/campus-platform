"""B12-1 c8/c9: citation projections preserve stored history and mask unavailable sources."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import make_transient_to_detached

from tests.owner_support import Actor
from app.auth.service import hash_password
from app.conversations import service as conversations
from app.core.clock import clock
from app.db.models import (
    Conversation,
    Document,
    DocumentChunk,
    DocumentVersion,
    Message,
    MessageCitation,
    User,
)
from app.knowledge import service as knowledge
from app.knowledge.sources import citation_source_projection
from app.rag.embedding import provider

API = "/api/v1"
PASSWORD = "b12-citation-synthetic-password"
TODAY = date(2026, 11, 20)
SOURCE_TEXT = "借阅登记须在截止日前完成。"
HISTORY_TEXT = "历史回答保留原始正文 [1]。"
CITATION_KEYS = {
    "citation_id", "citation_no", "title", "publisher", "version_no",
    "locator_text", "scope",
}
LIVE_CITATION_KEYS = CITATION_KEYS | {
    "source_ref", "state", "reason", "published_at", "effective_at", "accessible", "usable",
}
MESSAGE_KEYS = {
    "request_id", "status", "reason", "config_summary",
    "id", "role", "content", "answer_status", "reason_code", "created_at",
    "citations", "feedback",
}
SOURCE_REF_KEYS = {
    "source_kind", "source_id", "label", "scope", "publisher", "source_url",
    "file_name", "file_sha256", "captured_at", "effective_at", "expires_at",
    "usable", "availability_status", "block_reason",
}
SOURCE_KEYS = {
    "published_at", "effective_at", "reason", "usable", "source_url", "source_id",
    "document_id", "version_id",
    "citation_id", "citation_no", "title", "publisher", "version_no", "scope",
    "locator", "locator_text", "quote", "accessible", "state",
    "withdrawn_reason", "departments", "grades", "is_demo", "source_ref",
}
UNLINKED_SOURCE_REF = {
    "source_kind": "knowledge_version",
    "source_id": None,
    "label": "合成借阅资料 v2",
    "scope": "personal",
    "publisher": "合成发布者",
    "source_url": None,
    "file_name": None,
    "file_sha256": None,
    "captured_at": None,
    "effective_at": None,
    "expires_at": None,
    "usable": False,
    "availability_status": "blocked_by_source",
    "block_reason": "source_deleted",
}


def _actor(user):
    return Actor(
        user_id=user.id,
        role=user.role,
        session_id=0,
        status=user.status,
        username=user.username,
        display_name=user.display_name,
        department=user.department,
        grade=user.grade,
    )


def _login(client, user):
    from tests.owner_support import login_headers
    return login_headers(client, user)


def _citation_values(message_id, version_id, chunk_id):
    return {
        "message_id": message_id,
        "citation_no": 1,
        "chunk_id": chunk_id,
        "version_id": version_id,
        "quote_snapshot": SOURCE_TEXT,
        "locator_snapshot": '{"type":"page","page":3}',
        "title_snapshot": "合成借阅资料",
        "publisher_snapshot": "合成发布者",
        "version_no_snapshot": 2,
        "scope_snapshot": "personal",
    }


def _history(db, message_id):
    return tuple(db.execute(
        select(
            Message.content,
            Message.answer_status,
            Message.reason_code,
            Message.query_snapshot_json,
            Message.config_snapshot_json,
            Message.latency_json,
        ).where(Message.id == message_id)
    ).one())


@pytest.fixture
def citation_record(db_session, monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 11, 20, 1, tzinfo=timezone.utc))
    users = [
        User(
            username=username,
            password_hash=hash_password(PASSWORD),
            role="student",
            display_name="合成来源学生",
            department="合成学院",
            grade="2026级",
            status="active",
         school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
        for username in ("b12-citation-owner", "b12-citation-other")
    ]
    db_session.add_all(users)
    db_session.flush()
    owner, other = users
    document = Document(title="合成借阅资料", scope="personal", owner_id=owner.id, status="active")
    conversation = Conversation(user_id=owner.id, scope="personal", title="合成历史会话")
    db_session.add_all([document, conversation])
    db_session.flush()
    version = DocumentVersion(
        document_id=document.id,
        version_no=2,
        status="ready",
        publisher="合成发布者",
        source_url="https://source.invalid/synthetic",
        file_name="synthetic-source.txt",
        file_hash="a" * 64,
        effective_at=TODAY,
        expires_at=TODAY,
        build_state="ready",
        created_at=datetime(2026, 11, 19, 1),
    )
    message = Message(
        conversation_id=conversation.id,
        request_id="b12-history-original",
        role="assistant",
        content=HISTORY_TEXT,
        answer_status="answered",
        reason_code="OK",
        query_snapshot_json='{"historical":true}',
        config_snapshot_json='{"provider":"mock"}',
        latency_json='{"total_ms":7}',
    )
    db_session.add_all([version, message])
    db_session.flush()
    chunk = DocumentChunk(
        version_id=version.id,
        chunk_index=0,
        content=SOURCE_TEXT,
        locator_json='{"type":"page","page":3}',
        embedding_json=json.dumps(provider.embed([SOURCE_TEXT])[0]),
    )
    db_session.add(chunk)
    db_session.flush()
    citation = MessageCitation(**_citation_values(message.id, version.id, chunk.id))
    db_session.add(citation)
    db_session.commit()
    return SimpleNamespace(
        owner=owner, other=other, actor=_actor(owner), document=document,
        version=version, chunk=chunk, conversation=conversation,
        message=message, citation=citation,
    )


def test_c8_citation_without_context_preserves_seven_snapshot_fields(citation_record):
    assert conversations.citation_view(citation_record.citation) == {
        "citation_id": citation_record.citation.id,
        "citation_no": 1,
        "title": "合成借阅资料",
        "publisher": "合成发布者",
        "version_no": 2,
        "locator_text": "第 3 页",
        "scope": "personal",
    }


def test_c8_citation_with_context_appends_exact_source_projection(db_session, citation_record):
    record = citation_record
    result = conversations.citation_view(record.citation, db=db_session, actor=record.actor)
    assert set(result) == LIVE_CITATION_KEYS
    assert set(result["source_ref"]) == SOURCE_REF_KEYS
    assert result["source_ref"] == {
        "source_kind": "knowledge_version",
        "source_id": record.version.id,
        "label": "合成借阅资料 v2",
        "scope": "personal",
        "publisher": "合成发布者",
        "source_url": "https://source.invalid/synthetic",
        "file_name": "synthetic-source.txt",
        "file_sha256": "a" * 64,
        "captured_at": "2026-11-19T01:00:00Z",
        "effective_at": "2026-11-20",
        "expires_at": "2026-11-20",
        "usable": True,
        "availability_status": "usable",
        "block_reason": None,
    }


def test_c8_message_without_actor_preserves_admin_citation_shape(db_session, citation_record):
    result = conversations.message_view(db_session, citation_record.message)
    assert set(result) == MESSAGE_KEYS
    assert len(result["citations"]) == 1
    assert set(result["citations"][0]) == CITATION_KEYS
    assert result["content"] == HISTORY_TEXT


def test_c8_message_with_actor_projects_live_citation_keys(db_session, citation_record):
    record = citation_record
    result = conversations.message_view(db_session, record.message, actor=record.actor)
    assert set(result) == MESSAGE_KEYS
    assert len(result["citations"]) == 1
    assert set(result["citations"][0]) == LIVE_CITATION_KEYS
    assert set(result["citations"][0]["source_ref"]) == SOURCE_REF_KEYS
    assert result["citations"][0]["source_ref"]["source_id"] == record.version.id


def test_c8_http_send_replay_and_list_propagate_actor(client, citation_record):
    record = citation_record
    headers = _login(client, record.owner)
    endpoint = f"{API}/conversations/{record.conversation.id}/messages"
    body = {"content": SOURCE_TEXT, "client_request_id": "b12-source-http-send"}
    sent = client.post(endpoint, json=body, headers=headers)
    assert sent.status_code == 200, sent.text
    assert sent.json()["assistant"]["answer_status"] == "answered"
    assert sent.json()["replayed"] is False
    sent_message = sent.json()["assistant"]
    replay = client.post(endpoint, json=body, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json()["replayed"] is True
    assert replay.json()["assistant"]["id"] == sent_message["id"]
    listed = client.get(endpoint, headers=headers)
    assert listed.status_code == 200, listed.text
    listed_message = next(item for item in listed.json()["items"] if item["id"] == sent_message["id"])
    for message in (sent_message, replay.json()["assistant"], listed_message):
        assert message["citations"]
        for citation in message["citations"]:
            assert set(citation) == LIVE_CITATION_KEYS
            assert set(citation["source_ref"]) == SOURCE_REF_KEYS
            assert citation["source_ref"]["source_id"] == record.version.id
            assert citation["source_ref"]["usable"] is True


@pytest.mark.parametrize(
    "scope,document_status,version_status,effective_at,expires_at,reason,accessible,state,quote",
    [
        ("personal", "active", "ready", TODAY, TODAY, None, True, "available", SOURCE_TEXT),
        ("campus", "active", "withdrawn", None, None, "source_withdrawn", False, "withdrawn", ""),
        ("campus", "active", "published", None, date(2026, 11, 19), "source_expired", False, "expired", ""),
        ("campus", "active", "published", date(2026, 11, 21), None, "source_not_effective", False, "not_effective", ""),
        ("personal", "deleted", "ready", None, None, "source_deleted", False, "deleted", ""),
        ("campus", "deleted", "published", None, None, "source_deleted", False, "deleted", ""),
    ],
    ids=["available", "withdrawn", "expired", "future", "deleted-personal", "deleted-campus"],
)
def test_c8_c9_http_source_projects_availability_without_rewriting_history(
    client, db_session, citation_record, scope, document_status, version_status,
    effective_at, expires_at, reason, accessible, state, quote,
):
    record = citation_record
    record.document.scope = scope
    record.document.school_id = 3442 if scope == "campus" else None
    record.document.status = document_status
    record.version.status = version_status
    record.version.effective_at = effective_at
    record.version.expires_at = expires_at
    record.version.withdraw_reason = "合成下架原因" if version_status == "withdrawn" else ""
    record.citation.scope_snapshot = scope
    db_session.commit()
    original = _history(db_session, record.message.id)
    headers = _login(client, record.owner)
    response = client.get(f"{API}/sources/{record.citation.id}", headers=headers)
    assert response.status_code == 200, response.text
    source = response.json()
    assert set(source) == SOURCE_KEYS
    assert source["accessible"] is accessible
    assert source["state"] == state
    assert source["quote"] == quote
    assert source["locator"] == ({"type": "page", "page": 3} if accessible else {})
    assert source["locator_text"] == ("第 3 页" if accessible else "")
    assert source["withdrawn_reason"] == ("合成下架原因" if version_status == "withdrawn" else "")
    assert source["departments"] == []
    assert source["grades"] == []
    assert source["is_demo"] is False
    assert set(source["source_ref"]) == SOURCE_REF_KEYS
    assert source["source_ref"]["source_id"] == (record.version.id if accessible else None)
    if not accessible:
        assert all(source[key] is None for key in ("version_id", "document_id", "source_id", "source_url"))
        assert all(source["source_ref"][key] is None for key in ("file_name", "source_url", "file_sha256"))
    assert source["source_ref"]["block_reason"] == reason
    assert source["source_ref"]["usable"] is (reason is None)
    assert source["source_ref"]["availability_status"] == ("usable" if reason is None else "blocked_by_source")
    listed = client.get(f"{API}/conversations/{record.conversation.id}/messages", headers=headers)
    assert listed.status_code == 200, listed.text
    history = next(item for item in listed.json()["items"] if item["id"] == record.message.id)
    assert history["content"] == (HISTORY_TEXT if accessible else "")
    assert history["answer_status"] == "answered"
    assert history["reason_code"] == "OK"
    assert len(history["citations"]) == 1
    assert history["citations"][0]["source_ref"] == source["source_ref"]
    db_session.expire_all()
    assert _history(db_session, record.message.id) == original
    assert db_session.scalar(select(func.count(MessageCitation.id))) == 1


def test_c9_transient_missing_version_citation_is_unlinked(db_session, citation_record):
    record = citation_record
    citation = MessageCitation(id=900001, **_citation_values(record.message.id, 999999, 999999))
    result = conversations.citation_view(citation, db=db_session, actor=record.actor)
    assert set(result) == LIVE_CITATION_KEYS
    assert set(result["source_ref"]) == SOURCE_REF_KEYS
    assert result["source_ref"] == UNLINKED_SOURCE_REF
    assert db_session.scalar(select(func.count(MessageCitation.id))) == 1


def test_c8_get_source_missing_version_catches_not_found_and_keeps_deleted_shape(db_session, citation_record):
    record = citation_record
    original = _history(db_session, record.message.id)
    staged = MessageCitation(id=900001, **_citation_values(record.message.id, 999999, 999999))
    make_transient_to_detached(staged)
    db_session.add(staged)
    try:
        with db_session.no_autoflush:
            result = knowledge.get_source(record.actor, db_session, staged.id)
            assert set(result) == SOURCE_KEYS
            assert result["accessible"] is False
            assert result["state"] == "deleted"
            assert result["quote"] == ""
            assert result["withdrawn_reason"] == ""
            assert result["source_ref"] == UNLINKED_SOURCE_REF
            assert db_session.scalar(select(func.count(MessageCitation.id))) == 1
            assert _history(db_session, record.message.id) == original
    finally:
        db_session.expunge(staged)


def test_c8_citation_projection_hides_inaccessible_personal_source(db_session, citation_record):
    record = citation_record
    record.document.title = "改动后的私有标题"
    record.version.publisher = "改动后的私有发布者"
    record.version.version_no = 3
    record.version.published_at = TODAY
    db_session.commit()
    actor = _actor(record.other)
    result = conversations.citation_view(record.citation, db=db_session, actor=actor)
    assert set(result) == LIVE_CITATION_KEYS
    assert result["accessible"] is result["usable"] is False
    assert result["state"] == "not_applicable" and result["reason"] == "source_not_applicable"
    assert result["locator_text"] == ""
    assert result["published_at"] == result["effective_at"] == TODAY.isoformat()
    assert result["source_ref"] == {**UNLINKED_SOURCE_REF, "block_reason": "source_not_applicable"}
    projection = citation_source_projection(actor, db_session, record.citation)
    assert projection["quote"] == "" and projection["locator"] == {}
    assert all(projection[key] is None for key in ("source_url", "source_id", "document_id", "version_id"))


@pytest.mark.parametrize("case", ["missing", "foreign-conversation", "foreign-personal-document"])
def test_source_missing_and_unauthorized_are_404_without_history_mutation(client, db_session, citation_record, case):
    record = citation_record
    citation_id = record.citation.id
    if case == "missing":
        citation_id = 999999
    elif case == "foreign-conversation":
        record.conversation.user_id = record.other.id
    else:
        record.document.owner_id = record.other.id
    db_session.commit()
    original = _history(db_session, record.message.id)
    headers = _login(client, record.owner)
    response = client.get(f"{API}/sources/{citation_id}", headers=headers)
    assert response.status_code == 404, response.text
    assert {key: value for key, value in response.json().items() if key != "request_id"} == {
        "code": "NOT_FOUND", "message": "来源不存在", "detail": {},
    }
    assert "合成借阅资料" not in response.text
    assert SOURCE_TEXT not in response.text
    db_session.expire_all()
    assert _history(db_session, record.message.id) == original
    assert db_session.scalar(select(func.count(MessageCitation.id))) == 1
