"""Foxtrot R2 A1: immutable answer inputs and truthful terminal responses.

All races are deterministic: the provider pauses by invoking a callback after
retrieval, and that callback commits through an independent production Session.
No network, sleeps, test-only production APIs, or implementation snapshots are
needed. The existing file-backed SQLite fixtures supply transaction semantics.
"""
from __future__ import annotations

import base64
import copy
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import event, select

from app.auth.service import actor_from, create_session
from app.conversations import service
from app.core.clock import clock
from app.core.config import settings
from app.core.db import SessionLocal, engine
from app.core.errors import AppError
from app.db.models import (
    Conversation,
    DocumentChunk,
    DocumentSection,
    DocumentVersion,
    Message,
    MessageCitation,
    User,
    UserLlmSetting,
    UserSession,
)
from app.rag import retrieval
from app.rag.embedding import provider as embedding
from tests.test_m2b_retrieval import corpus

QUESTION = "学籍登记"
TEXT = "学籍登记须在截止日前完成。"
SIBLING_TEXT = "学籍登记逾期应联系辅导员补办。"
ANSWER = "学籍登记须在截止日前完成。[1]"
CONFIG_FIELDS = {
    "provider", "model_name", "scope", "embedding_model",
    "embedding_dimension", "top_k", "candidate_k", "chunking",
    "thresholds", "reranker", "prompt_version",
}


class PausingProvider:
    """An in-memory transport; retrieval, prompts and persistence remain real."""

    model = "foxtrot-model-before"

    def __init__(self):
        self.before_answer = None
        self.prompts = []

    def generate(self, system, user):
        self.prompts.append((system, user))
        if self.before_answer is not None:
            self.before_answer()
        return ANSWER

    def generate_stream(self, system, user):
        answer = self.generate(system, user)
        yield answer[:8]
        yield answer[8:]


@pytest.fixture
def answer_scene(db_session, monkeypatch):
    monkeypatch.setattr(settings, "model_provider", "mock")
    monkeypatch.setattr(settings, "rag_top_k", 3)
    monkeypatch.setattr(settings, "rag_candidate_k", 10)
    monkeypatch.setattr(
        settings, "llm_key_master_secret",
        "v1:" + base64.b64encode(b"f" * 32).decode(),
    )
    user = User(
        username="foxtrot-answer-owner", password_hash="!", role="student",
        display_name="合成事务账号", department="合成学院", grade="2023级",
        school_id=3442,
     workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(user)
    db_session.flush()
    conversation = Conversation(user_id=user.id, scope="campus")
    db_session.add(conversation)
    _, session = create_session(db_session, user)
    actor = actor_from(user, session)
    transport = PausingProvider()
    monkeypatch.setattr(service, "get_llm", lambda: transport)
    scene = SimpleNamespace(
        actor=actor, user_id=user.id, session_id=session.id,
        conversation_id=conversation.id, transport=transport,
    )
    db_session.rollback()
    return scene


def _source(db, *, title="合成登记规章", hierarchy=False):
    document, version, chunk = corpus(
        db, TEXT, title, section=TEXT + SIBLING_TEXT if hierarchy else None,
    )
    if hierarchy:
        db.add(DocumentChunk(
            version_id=version.id, chunk_index=1, content=SIBLING_TEXT,
            heading_path="第二条", section_id=chunk.section_id,
            span_start=len(TEXT), span_end=len(TEXT) + len(SIBLING_TEXT),
            embedding_json=json.dumps(embedding.embed([SIBLING_TEXT])[0]),
        ))
        db.commit()
    return SimpleNamespace(
        document_id=document.id, version_id=version.id, chunk_id=chunk.id,
        section_id=chunk.section_id,
    )


def _watch_retrieval(monkeypatch, *, top_k=None, candidate_k=None):
    """Observe real evidence, optionally exercising actual nondefault limits."""
    original = retrieval.retrieve
    observations = []

    def retrieve(*args, **kwargs):
        if top_k is not None:
            kwargs["top_k"] = top_k
        if candidate_k is not None:
            kwargs["candidate_k"] = candidate_k
        evidence = original(*args, **kwargs)
        observations.append(copy.deepcopy(list(evidence)))
        return evidence

    monkeypatch.setattr(retrieval, "retrieve", retrieve)
    return observations


def _send(scene, db, request_id):
    return service.send_message(
        scene.actor, db, scene.conversation_id, QUESTION, request_id,
    )


def _assistant_rows(scene, request_id):
    with SessionLocal() as db:
        return db.scalars(select(Message).where(
            Message.conversation_id == scene.conversation_id,
            Message.request_id == request_id,
            Message.role == "assistant",
        )).all()


def _assert_terminal(view, request_id, status, reason):
    assert view["request_id"] == request_id
    assert view["status"] == view["answer_status"] == status
    assert view["reason"] == view["reason_code"] == reason
    assert CONFIG_FIELDS <= view["config_summary"].keys()


def _assert_unavailable(scene, payload, request_id):
    assistant = payload["assistant"]
    _assert_terminal(assistant, request_id, "refused", "SOURCE_UNAVAILABLE")
    assert assistant["content"] == ""
    assert assistant["citations"] == []
    rows = _assistant_rows(scene, request_id)
    assert len(rows) == 1
    assert rows[0].content == ""
    assert rows[0].answer_status == "refused"
    assert rows[0].reason_code == "SOURCE_UNAVAILABLE"
    with SessionLocal() as other:
        assert other.scalars(select(MessageCitation).where(
            MessageCitation.message_id == rows[0].id,
        )).all() == []


def _enable_split(scene, db):
    db.add(UserLlmSetting(
        user_id=scene.user_id, mode="local_gateway",
        model_name="foxtrot-local-before",
    ))
    db.commit()


def _prepare(scene, db, request_id):
    ready = service.prepare_retrieval(
        scene.actor, db, scene.conversation_id, QUESTION, request_id,
    )
    assert ready["status"] == "ready"
    assert len(ready["retrieval_ticket"].encode()) < 1024
    return ready


def _commit(scene, db, ready):
    return service.commit_local_answer(
        scene.actor, db, scene.conversation_id,
        ready["retrieval_ticket"], ANSWER,
    )


def test_provider_generation_returns_transaction_and_connection_to_pool(
    db_session, answer_scene,
):
    """A slow provider must not keep the retrieval read transaction alive."""
    _source(db_session)
    observed = []

    def inspect_generation_boundary():
        observed.append((db_session.in_transaction(), engine.pool.checkedout()))

    answer_scene.transport.before_answer = inspect_generation_boundary
    payload = _send(answer_scene, db_session, "foxtrot-release-connection")

    assert observed == [(False, 0)]
    assert payload["assistant"]["answer_status"] == "answered"
    assert payload["assistant"]["content"] == ANSWER


def test_withdrawing_uncited_input_discards_the_entire_generated_answer(
    db_session, answer_scene, monkeypatch,
):
    """Checking only citation [1] would miss a withdrawn second prompt input."""
    _source(db_session, title="登记规章甲")
    _source(db_session, title="登记规章乙")
    observed = _watch_retrieval(monkeypatch)

    def withdraw_uncited_input():
        evidence = observed[-1]
        assert len(evidence) == 2
        assert evidence[1]["title"] in answer_scene.transport.prompts[-1][1]
        with SessionLocal() as other:
            other.get(DocumentVersion, evidence[1]["version_id"]).status = "withdrawn"
            other.commit()

    answer_scene.transport.before_answer = withdraw_uncited_input
    request_id = "foxtrot-uncited-withdrawn"
    payload = _send(answer_scene, db_session, request_id)

    _assert_unavailable(answer_scene, payload, request_id)


@pytest.mark.parametrize("change", [
    "chunk_content", "chunk_locator", "version_publisher", "parent_content",
    "parent_locator", "matched_child_content", "matched_child_offset",
])
def test_same_version_edits_to_any_prompt_input_refuse_stale_generation(
    db_session, answer_scene, monkeypatch, change,
):
    """Existing version/chunk IDs and stale content_hash cannot bless new bytes."""
    _source(db_session, hierarchy=True)
    observed = _watch_retrieval(monkeypatch)

    def edit_in_place():
        evidence = observed[-1]
        assert len(evidence) == 1
        item = evidence[0]
        assert len(item["matched_spans"]) == 2
        sibling_id = next(
            span["chunk_id"] for span in item["matched_spans"]
            if span["chunk_id"] != item["chunk_id"]
        )
        with SessionLocal() as other:
            chunk = other.get(DocumentChunk, item["chunk_id"])
            parent = other.get(DocumentSection, item["section_id"])
            version = other.get(DocumentVersion, item["version_id"])
            if change == "chunk_content":
                chunk.content = "学籍登记规则已被同版重建替换。"
            elif change == "chunk_locator":
                chunk.locator_json = '{"page":99}'
            elif change == "version_publisher":
                version.publisher = "变更后的合成发布者"
            elif change == "parent_content":
                parent.content += "登记条件已修改，原回答不再成立。"
            elif change == "parent_locator":
                parent.locator_json = '{"heading_path":"变更后的父节"}'
            elif change == "matched_child_content":
                other.get(DocumentChunk, sibling_id).content = "登记补办规则已变化。"
            else:
                other.get(DocumentChunk, sibling_id).span_start += 1
            other.commit()

    answer_scene.transport.before_answer = edit_in_place
    request_id = "foxtrot-same-version-" + change
    payload = _send(answer_scene, db_session, request_id)

    _assert_unavailable(answer_scene, payload, request_id)


@pytest.mark.parametrize("field,new_value", [
    ("department", "变更后的学院"), ("grade", "2024级"),
])
def test_current_profile_is_rechecked_after_generation(
    db_session, answer_scene, field, new_value,
):
    source = _source(db_session)
    version = db_session.get(DocumentVersion, source.version_id)
    version.departments_json = '["合成学院"]'
    version.grades_json = '["2023级"]'
    db_session.commit()

    def change_profile():
        with SessionLocal() as other:
            setattr(other.get(User, answer_scene.user_id), field, new_value)
            other.commit()

    answer_scene.transport.before_answer = change_profile
    request_id = "foxtrot-profile-" + field
    payload = _send(answer_scene, db_session, request_id)

    _assert_unavailable(answer_scene, payload, request_id)


@pytest.mark.parametrize("revocation,status_code", [
    ("session", 401), ("conversation", 404),
])
def test_revocation_during_generation_prevents_an_assistant_write(
    db_session, answer_scene, revocation, status_code,
):
    _source(db_session)

    def revoke():
        with SessionLocal() as other:
            if revocation == "session":
                other.get(UserSession, answer_scene.session_id).revoked_at = (
                    clock.now().replace(tzinfo=None)
                )
            else:
                other.get(Conversation, answer_scene.conversation_id).deleted_at = (
                    clock.now().replace(tzinfo=None)
                )
            other.commit()

    answer_scene.transport.before_answer = revoke
    request_id = "foxtrot-revoked-" + revocation
    with pytest.raises(AppError) as failure:
        _send(answer_scene, db_session, request_id)

    assert failure.value.status_code == status_code
    assert _assistant_rows(answer_scene, request_id) == []


def test_first_committed_cancellation_wins_over_late_provider_result(
    db_session, answer_scene,
):
    _source(db_session)
    request_id = "foxtrot-cancel-first"
    cancelled = []

    def commit_cancellation():
        with SessionLocal() as other:
            cancelled.append(service.cancel_message(
                answer_scene.actor, other, answer_scene.conversation_id, request_id,
            ))

    answer_scene.transport.before_answer = commit_cancellation
    payload = _send(answer_scene, db_session, request_id)

    assert payload["replayed"] is True
    assert payload["assistant"]["id"] == cancelled[0]["assistant"]["id"]
    _assert_terminal(payload["assistant"], request_id, "cancelled", "USER_CANCELLED")
    assert payload["assistant"]["content"] == ""
    assert payload["assistant"]["citations"] == []
    assert len(_assistant_rows(answer_scene, request_id)) == 1


def test_history_and_replay_keep_actual_generation_config_after_settings_change(
    db_session, answer_scene, monkeypatch,
):
    _source(db_session)
    _watch_retrieval(monkeypatch, top_k=2, candidate_k=7)

    def change_settings():
        monkeypatch.setattr(settings, "rag_top_k", 4)
        monkeypatch.setattr(settings, "rag_candidate_k", 11)
        monkeypatch.setattr(settings, "llm_model", "foxtrot-model-after")
        with SessionLocal() as other:
            other.add(UserLlmSetting(
                user_id=answer_scene.user_id, mode="local_gateway",
                model_name="foxtrot-local-after", base_url="http://private-endpoint.invalid",
                api_key_ciphertext="synthetic-ciphertext-must-stay-private",
            ))
            other.commit()

    answer_scene.transport.before_answer = change_settings
    request_id = "foxtrot-frozen-config"
    payload = _send(answer_scene, db_session, request_id)
    assistant = payload["assistant"]

    _assert_terminal(assistant, request_id, "answered", "OK")
    assert payload["user"]["request_id"] == request_id
    summary = assistant["config_summary"]
    assert summary["provider"] == "mock"
    assert summary["model_name"] == "foxtrot-model-before"
    assert summary["scope"] == "campus"
    assert summary["top_k"] == 2
    assert summary["candidate_k"] == 7
    assert summary["embedding_model"] == "mock-hash-bigram-v1"
    assert summary["embedding_dimension"] == embedding.dimension
    assert summary["prompt_version"]
    encoded = json.dumps(summary, ensure_ascii=False)
    assert "private-endpoint" not in encoded
    assert "synthetic-ciphertext" not in encoded
    assert "api_key" not in encoded
    assert TEXT not in encoded
    history = service.get_conversation(
        answer_scene.actor, db_session, answer_scene.conversation_id,
    )
    historical = next(m for m in history["messages"] if m["role"] == "assistant")
    assert historical == assistant
    replay = _send(answer_scene, db_session, request_id)
    assert replay["replayed"] is True
    assert replay["assistant"] == assistant


def test_legacy_hardcoded_config_is_reported_as_unknown(db_session, answer_scene):
    message = Message(
        conversation_id=answer_scene.conversation_id, request_id="foxtrot-legacy",
        role="assistant", content="旧回答", answer_status="refused", reason_code="NO_EVIDENCE",
        config_snapshot_json=json.dumps({
            "provider": "mock", "top_k": 5, "chunk_target": 600, "scope": "campus",
        }),
    )
    db_session.add(message)
    db_session.commit()

    view = service.message_view(db_session, message, actor=answer_scene.actor)

    _assert_terminal(view, "foxtrot-legacy", "refused", "NO_EVIDENCE")
    assert view["config_summary"]["model_name"] is None
    assert view["config_summary"]["top_k"] is None


@pytest.mark.parametrize("change", ["chunk_content", "parent_content", "matched_child_content"])
def test_split_commit_rejects_same_version_input_changes_after_prepare(
    db_session, answer_scene, change,
):
    _source(db_session, hierarchy=True)
    _enable_split(answer_scene, db_session)
    request_id = "foxtrot-split-edit-" + change
    ready = _prepare(answer_scene, db_session, request_id)
    assert len(ready["evidence"]) == 1
    item = ready["evidence"][0]
    assert len(item["matched_spans"]) == 2

    with SessionLocal() as other:
        if change == "parent_content":
            other.get(DocumentSection, item["section_id"]).content += "登记条件已修改。"
        else:
            chunk_id = item["chunk_id"]
            if change == "matched_child_content":
                chunk_id = next(
                    span["chunk_id"] for span in item["matched_spans"]
                    if span["chunk_id"] != item["chunk_id"]
                )
            other.get(DocumentChunk, chunk_id).content = "登记规则已在同一版本中替换。"
        other.commit()

    payload = _commit(answer_scene, db_session, ready)

    _assert_unavailable(answer_scene, payload, request_id)
    with pytest.raises(AppError) as replay:
        _commit(answer_scene, db_session, ready)
    assert replay.value.code == "TICKET_REPLAYED"


def test_split_commit_uses_config_frozen_at_prepare(
    db_session, answer_scene, monkeypatch,
):
    _source(db_session)
    _enable_split(answer_scene, db_session)
    _watch_retrieval(monkeypatch, top_k=2, candidate_k=7)
    request_id = "foxtrot-split-frozen-config"
    ready = _prepare(answer_scene, db_session, request_id)

    with SessionLocal() as other:
        model = other.scalar(select(UserLlmSetting).where(
            UserLlmSetting.user_id == answer_scene.user_id,
        ))
        model.model_name = "foxtrot-local-after"
        other.commit()
    monkeypatch.setattr(settings, "rag_top_k", 4)
    monkeypatch.setattr(settings, "rag_candidate_k", 11)

    payload = _commit(answer_scene, db_session, ready)

    _assert_terminal(payload["assistant"], request_id, "answered", "OK")
    summary = payload["assistant"]["config_summary"]
    assert summary["provider"] == "local_gateway"
    assert summary["model_name"] == "foxtrot-local-before"
    assert summary["top_k"] == 2
    assert summary["candidate_k"] == 7
    historical = service.get_conversation(
        answer_scene.actor, db_session, answer_scene.conversation_id,
    )
    assert next(
        m for m in historical["messages"] if m["role"] == "assistant"
    )["config_summary"] == summary


def test_stream_commit_failure_emits_error_without_a_fake_persisted_done(
    db_session, answer_scene,
):
    """The write itself fails; a fabricated assistant must not become `done`."""
    _source(db_session)
    request_id = "foxtrot-stream-commit-failure"
    rejected_commits = []

    def reject_assistant_commit(db):
        assistant_id = db.scalar(select(Message.id).where(
            Message.conversation_id == answer_scene.conversation_id,
            Message.request_id == request_id,
            Message.role == "assistant",
        ))
        if assistant_id is not None:
            rejected_commits.append(assistant_id)
            raise RuntimeError("synthetic-persistence-diagnostic-must-stay-private")

    event.listen(db_session, "before_commit", reject_assistant_commit)
    try:
        events = list(service.stream_message(
            answer_scene.actor, db_session, answer_scene.conversation_id,
            QUESTION, request_id,
        ))
    finally:
        event.remove(db_session, "before_commit", reject_assistant_commit)

    names = [item.splitlines()[0].removeprefix("event: ") for item in events]
    assert rejected_commits
    assert "delta" in names
    assert "error" in names
    assert "done" not in names
    assert "synthetic-persistence-diagnostic" not in "".join(events)
    assert _assistant_rows(answer_scene, request_id) == []


def test_split_cancel_before_commit_consumes_ticket_without_user_message(db_session, answer_scene):
    scene = answer_scene
    _source(db_session, hierarchy=True)
    _enable_split(scene, db_session)
    ready = _prepare(scene, db_session, "split-cancel-first")
    pending = db_session.scalar(select(Message).where(Message.role == "rag_pending"))
    assert TEXT not in pending.query_snapshot_json and SIBLING_TEXT not in pending.query_snapshot_json
    assert "llm_context" not in pending.query_snapshot_json
    assert "_fingerprint" not in ready["evidence"][0]
    cancelled = service.cancel_message(scene.actor, db_session, scene.conversation_id, "split-cancel-first")
    replay = _commit(scene, db_session, ready)
    assert replay["replayed"] and replay["assistant"] == cancelled["assistant"]
    assert db_session.scalars(select(Message.role).where(
        Message.conversation_id == scene.conversation_id)).all() == ["assistant"]
    with pytest.raises(AppError) as reused:
        _commit(scene, db_session, ready)
    assert reused.value.code == "TICKET_REPLAYED"


def test_split_requires_the_preparing_session(db_session, answer_scene):
    scene = answer_scene
    _source(db_session)
    _enable_split(scene, db_session)
    ready = _prepare(scene, db_session, "split-session-check")
    user = db_session.get(User, scene.user_id)
    _, session = create_session(db_session, user)
    with pytest.raises(AppError) as changed:
        service.commit_local_answer(actor_from(user, session), db_session, scene.conversation_id,
                                    ready["retrieval_ticket"], ANSWER)
    assert changed.value.code == "TICKET_INVALID"
    assert _commit(scene, db_session, ready)["assistant"]["status"] == "answered"


def test_prepare_refuses_change_between_retrieval_and_freeze(db_session, answer_scene, monkeypatch):
    _source(db_session)
    _enable_split(answer_scene, db_session)
    original = retrieval.retrieve

    def withdraw_after_search(*args, **kwargs):
        evidence = original(*args, **kwargs)
        with SessionLocal() as other:
            other.get(DocumentVersion, evidence[0]["version_id"]).status = "withdrawn"
            other.commit()
        return evidence

    monkeypatch.setattr(retrieval, "retrieve", withdraw_after_search)
    response = service.prepare_retrieval(answer_scene.actor, db_session, answer_scene.conversation_id,
                                         QUESTION, "split-race")
    assert response["retrieval_ticket"] is None and "evidence" not in response
    _assert_unavailable(answer_scene, response, "split-race")


def test_stream_releases_connection_and_revokes_uncited_input(db_session, answer_scene, monkeypatch):
    _source(db_session, title="登记规章甲")
    _source(db_session, title="登记规章乙")
    observed = _watch_retrieval(monkeypatch)
    connections = []

    def withdraw():
        connections.append((db_session.in_transaction(), engine.pool.checkedout()))
        with SessionLocal() as other:
            other.get(DocumentVersion, observed[-1][1]["version_id"]).status = "withdrawn"
            other.commit()

    answer_scene.transport.before_answer = withdraw
    events = list(service.stream_message(answer_scene.actor, db_session, answer_scene.conversation_id,
                                         QUESTION, "stream-revoke-uncited"))
    assert connections == [(False, 0)]
    assert [ev.splitlines()[0] for ev in events[-2:]] == ["event: revoked", "event: done"]
    done = json.loads(events[-1].split("data: ", 1)[1])
    assert done["clear_draft"] is True
    _assert_unavailable(answer_scene, done, "stream-revoke-uncited")


def test_history_masks_answers_after_uncited_withdrawal_or_cascaded_citation_delete(
    db_session, answer_scene, monkeypatch,
):
    _source(db_session, title="登记规章甲")
    _source(db_session, title="登记规章乙")
    observed = _watch_retrieval(monkeypatch)
    before = _send(answer_scene, db_session, "history-inputs")["assistant"]
    assert before["content"] == ANSWER and len(before["citations"]) == 1
    cited, uncited = observed[-1]
    version = db_session.get(DocumentVersion, uncited["version_id"])
    version.status = "withdrawn"
    db_session.commit()
    assert _send(answer_scene, db_session, "history-inputs")["assistant"]["content"] == ""
    version.status = "published"
    db_session.delete(db_session.get(DocumentChunk, cited["chunk_id"]))
    db_session.commit()
    replay = _send(answer_scene, db_session, "history-inputs")["assistant"]
    assert replay["content"] == "" and replay["citations"] == []


def test_snapshot_filters_nested_private_fields_before_display_and_storage():
    snapshot = service.inputs.config_snapshot("campus", {"retrieval_executed": True,
        "embedding_model": "/private/models/embed", "rerank_model": "https://private.invalid"},
        provider="byok", model="sk-synthetic-private")
    assert "private" not in json.dumps(snapshot)
    snapshot["chunking"]["api_key"] = "private"
    snapshot["thresholds"]["sim_min"] = "private"
    snapshot["reranker"].update(base_url="private", model="/private/model")
    snapshot["raw_prompt"] = "private"
    assert "private" not in json.dumps(service.inputs.config_summary(json.dumps(snapshot)))


@pytest.mark.parametrize("withdraw_last", [False, True])
def test_split_uses_configured_top_k_beyond_ticket_capacity(db_session, answer_scene, monkeypatch, withdraw_last):
    monkeypatch.setattr(settings, "rag_top_k", 7)
    for index in range(7):
        _source(db_session, title=f"合成登记规章{index}")
    _enable_split(answer_scene, db_session)
    ready = _prepare(answer_scene, db_session, "split-seven-inputs")
    assert len(ready["evidence"]) == 7
    assert ready["evidence"][6]["title"] in ready["user_prompt"]
    with pytest.raises(AppError) as out_of_range:
        service.commit_local_answer(answer_scene.actor, db_session, answer_scene.conversation_id,
                                    ready["retrieval_ticket"], "学籍登记要求 [8]")
    assert out_of_range.value.code == "CITATION_INVALID"
    if withdraw_last:
        version = db_session.get(DocumentVersion, ready["evidence"][6]["version_id"])
        version.status = "withdrawn"
        db_session.commit()
    monkeypatch.setattr(settings, "rag_top_k", 2)
    response = service.commit_local_answer(answer_scene.actor, db_session, answer_scene.conversation_id,
                                           ready["retrieval_ticket"], "学籍登记要求 [6]")
    assert response["assistant"]["config_summary"]["top_k"] == 7
    if withdraw_last:
        _assert_unavailable(answer_scene, response, "split-seven-inputs")
    else:
        assert response["assistant"]["status"] == "answered"
        assert response["assistant"]["citations"][0]["citation_no"] == 6


def test_split_ticket_binds_order_of_all_pending_references(db_session, answer_scene, monkeypatch):
    monkeypatch.setattr(settings, "rag_top_k", 7)
    for index in range(7):
        _source(db_session, title=f"合成登记规章{index}")
    _enable_split(answer_scene, db_session)
    ready = _prepare(answer_scene, db_session, "split-order")
    pending = db_session.scalar(select(Message).where(Message.role == "rag_pending"))
    snapshot = json.loads(pending.query_snapshot_json)
    refs = snapshot["_evidence"]
    refs[5], refs[6] = refs[6], refs[5]
    snapshot["_references_sha256"] = service.inputs.digest(refs)
    pending.query_snapshot_json = json.dumps(snapshot)
    db_session.commit()
    with pytest.raises(AppError) as changed:
        _commit(answer_scene, db_session, ready)
    assert changed.value.code == "TICKET_INVALID"
    assert _assistant_rows(answer_scene, "split-order") == []
