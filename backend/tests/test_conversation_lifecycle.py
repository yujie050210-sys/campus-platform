"""B12-1 lifecycle contracts against the isolated file-backed SQLite database."""
from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import event, func, inspect, select, text, update
from sqlalchemy.exc import OperationalError

from tests.owner_support import Actor
from app.auth.service import hash_password
from app.conversations import service
from app.core.db import SessionLocal, engine
from app.core.errors import AppError
from app.db.models import (
    Conversation,
    Document,
    DocumentChunk,
    DocumentVersion,
    Message,
    MessageCitation,
    RetrievalRecord,
    StudyTask,
    User,
)
from app.rag.embedding import provider

API = "/api/v1"
PASSWORD = "b12-synthetic-password"
QUESTION = "学籍登记截止日前要做什么？"
SOURCE_TEXT = "学籍登记规定：学生需在截止日前完成登记。逾期需联系辅导员补办。"


@pytest.fixture
def lifecycle(db_session):
    user = User(
        username="b12-lifecycle-student",
        password_hash=hash_password(PASSWORD),
        role="student",
        display_name="合成测试账号",
        department="人工智能学院",
        grade="2023级",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(user)
    db_session.flush()
    conversation = Conversation(user_id=user.id, scope="personal", title="新会话")
    db_session.add(conversation)
    db_session.commit()
    actor = Actor(
        user_id=user.id,
        role=user.role,
        session_id=0,
        status=user.status,
        username=user.username,
        display_name=user.display_name,
        department=user.department,
        grade=user.grade,
    )
    return actor, conversation


def _source(db, owner_id, *, title="生命周期合成资料", content=SOURCE_TEXT):
    document = Document(title=title, scope="personal", owner_id=owner_id, status="active")
    db.add(document)
    db.flush()
    version = DocumentVersion(
        document_id=document.id,
        version_no=1,
        status="ready",
        file_name=f"{title}.md",
        publisher="合成测试资料",
        build_state="ready",
        chunk_count=1,
    )
    db.add(version)
    db.flush()
    chunk = DocumentChunk(
        version_id=version.id,
        chunk_index=0,
        content=content,
        locator_json='{"heading_path":"登记"}',
        embedding_json=json.dumps(provider.embed([content])[0]),
    )
    db.add(chunk)
    db.commit()
    return document, version, chunk


def _evidence(source, number=1):
    document, version, chunk = source
    return {
        "_fingerprint": service.inputs.evidence_fingerprint(inspect(chunk).session, {
            "chunk_id": chunk.id, "version_id": version.id,
        }),
        "source_id": f"S{number}",
        "chunk_id": chunk.id,
        "version_id": version.id,
        "version_no": version.version_no,
        "build_id": version.id,
        "text": chunk.content,
        "title": document.title,
        "publisher": version.publisher,
        "locator": json.loads(chunk.locator_json),
        "heading_path": chunk.heading_path,
        "raw_distance": 0.0,
        "similarity": 1.0,
        "coverage": 1.0,
        "rank": number - 1,
        "scope": document.scope,
        "is_demo": False,
    }


def _generated(evidence):
    return (
        {"status": "answered", "answer": "学生需在截止日前完成登记。[1]", "citation_ids": [1], "reason_code": "OK"},
        {"scope": "personal", "usable_version_ids": [item["version_id"] for item in evidence]},
        evidence,
    )


def _setter():
    setter = getattr(service, "set_generation_hook", None)
    assert callable(setter), "B12-1 requires set_generation_hook"
    return setter


def _cancel(actor, db, conversation_id, request_id):
    cancel = getattr(service, "cancel_message", None)
    assert callable(cancel), "B12-1 requires cancel_message"
    return cancel(actor, db, conversation_id, request_id)


def _assistant_rows(conversation_id, request_id):
    with SessionLocal() as db:
        return db.scalars(
            select(Message).where(
                Message.conversation_id == conversation_id,
                Message.request_id == request_id,
                Message.role == "assistant",
            )
        ).all()


def _assert_cancelled(payload):
    assert payload["assistant"]["answer_status"] == "cancelled"
    assert payload["assistant"]["reason_code"] == "USER_CANCELLED"
    assert payload["assistant"]["content"] == ""
    assert payload["assistant"]["citations"] == []


def _login(client, actor):
    from tests.owner_support import login_headers
    return login_headers(client, actor)


def test_c1_generation_checkpoint_allows_another_connection_to_commit_study_task(db_session, lifecycle, b01_db_path):
    actor, conversation = lifecycle
    setter = _setter()
    observed = []

    def write_from_another_connection():
        with SessionLocal() as other:
            assert Path(other.get_bind().url.database).resolve() == b01_db_path.resolve()
            other.execute(text("PRAGMA busy_timeout=200"))
            other.add(StudyTask(
                owner_id=actor.user_id,
                title="B12 independent writer",
                scheduled_date=date(2026, 11, 20),
            ))
            other.commit()
        observed.append("committed")

    setter(write_from_another_connection)
    try:
        payload = service.send_message(actor, db_session, conversation.id, QUESTION, "b12-c1-writer")
    finally:
        setter(None)

    assert observed == ["committed"]
    assert payload["assistant"]["answer_status"] == "refused"
    with SessionLocal() as other:
        task = other.scalar(select(StudyTask).where(StudyTask.title == "B12 independent writer"))
        assert task is not None
        assert task.owner_id == actor.user_id


def test_c2_generation_checkpoint_sees_committed_user_without_assistant(db_session, lifecycle, b01_db_path):
    actor, conversation = lifecycle
    conversation_id = conversation.id
    request_id = "b12-c2-visible-user"
    setter = _setter()
    observations = []

    def read_from_another_connection():
        with closing(sqlite3.connect(str(b01_db_path), timeout=0.2)) as other:
            observations.extend(other.execute(
                "SELECT role,content FROM message WHERE conversation_id=? AND request_id=? ORDER BY id",
                (conversation_id, request_id),
            ).fetchall())

    setter(read_from_another_connection)
    try:
        payload = service.send_message(actor, db_session, conversation_id, QUESTION, request_id)
    finally:
        setter(None)

    assert observations == [("user", QUESTION)]
    assert payload["user"]["content"] == QUESTION
    with SessionLocal() as other:
        assert other.get(Conversation, conversation_id).title == QUESTION[:30]


@pytest.mark.parametrize("change", ["withdrawn", "deleted", "foreign_owner"])
def test_c3_revalidation_expires_cached_source_and_preserves_retrieval(
    db_session, lifecycle, monkeypatch, change
):
    actor, conversation = lifecycle
    source = _source(db_session, actor.user_id)
    document, version, chunk = source
    document_id, version_id, chunk_id = document.id, version.id, chunk.id
    evidence = [_evidence(source)]
    cached = []
    if change == "foreign_owner":
        other_user = User(username="b12-other-owner", password_hash="unused", role="student", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
        db_session.add(other_user)
        db_session.commit()
        other_user_id = other_user.id

    def generate_with_cached_objects(actor_arg, db, conversation_arg, content):
        assert actor_arg.user_id == actor.user_id
        assert content == QUESTION
        cached.extend([db.get(Document, document_id), db.get(DocumentVersion, version_id)])
        assert cached[0] is document
        assert cached[1] is version
        assert cached[0].status == "active"
        assert cached[1].status == "ready"
        assert db.scalar(select(DocumentVersion.id).where(DocumentVersion.id == version_id)) == version_id
        return _generated(evidence)

    def invalidate_from_another_session():
        with SessionLocal() as other:
            if change == "withdrawn":
                other.execute(update(DocumentVersion).where(DocumentVersion.id == version_id).values(status="withdrawn"))
            elif change == "deleted":
                other.execute(update(Document).where(Document.id == document_id).values(status="deleted"))
            else:
                other.execute(update(Document).where(Document.id == document_id).values(owner_id=other_user_id))
            other.commit()
        assert cached[0].status == "active"
        assert cached[1].status == "ready"

    monkeypatch.setattr(service, "_answer", generate_with_cached_objects)
    setter = _setter()
    setter(invalidate_from_another_session)
    try:
        payload = service.send_message(actor, db_session, conversation.id, QUESTION, f"b12-c3-{change}")
    finally:
        setter(None)

    assistant = payload["assistant"]
    assert assistant["answer_status"] == "refused"
    assert assistant["reason_code"] == "SOURCE_UNAVAILABLE"
    assert assistant["content"] == ""
    assert assistant["citations"] == []
    with SessionLocal() as other:
        assert other.scalar(select(func.count()).select_from(MessageCitation).where(
            MessageCitation.message_id == assistant["id"]
        )) == 0
        records = other.scalars(select(RetrievalRecord).where(RetrievalRecord.message_id == assistant["id"])).all()
        assert len(records) == 1
        assert records[0].chunk_id == chunk_id
        assert records[0].build_id == version_id


def test_c4_withdrawing_uncited_evidence_refuses_the_whole_answer(db_session, lifecycle, monkeypatch):
    actor, conversation = lifecycle
    selected = _source(db_session, actor.user_id, title="被引用资料")
    unused = _source(db_session, actor.user_id, title="未引用资料")
    unused_id = unused[1].id
    evidence = [_evidence(selected), _evidence(unused, 2)]
    monkeypatch.setattr(service, "_answer", lambda *args: _generated(evidence))
    setter = _setter()

    def withdraw_unused():
        with SessionLocal() as other:
            other.execute(update(DocumentVersion).where(DocumentVersion.id == unused_id).values(status="withdrawn"))
            other.commit()

    setter(withdraw_unused)
    try:
        payload = service.send_message(actor, db_session, conversation.id, QUESTION, "b12-c4-uncited")
    finally:
        setter(None)

    assert payload["assistant"]["answer_status"] == "refused"
    assert payload["assistant"]["reason_code"] == "SOURCE_UNAVAILABLE"
    assert payload["assistant"]["content"] == "" and payload["assistant"]["citations"] == []
    with SessionLocal() as other:
        citation = other.scalar(select(MessageCitation).where(MessageCitation.message_id == payload["assistant"]["id"]))
        assert citation is None
        records = other.scalars(select(RetrievalRecord).where(RetrievalRecord.message_id == payload["assistant"]["id"])).all()
        assert len(records) == 2
        assert not any(record.selected for record in records)


def test_c5_cancel_during_generation_wins_and_send_replays_one_terminal(db_session, lifecycle):
    actor, conversation = lifecycle
    conversation_id = conversation.id
    request_id = "b12-c5-cancel-first"
    cancellations = []
    setter = _setter()

    def cancel_from_another_session():
        with SessionLocal() as other:
            cancellations.append(_cancel(actor, other, conversation_id, request_id))

    setter(cancel_from_another_session)
    try:
        payload = service.send_message(actor, db_session, conversation_id, QUESTION, request_id)
    finally:
        setter(None)

    assert len(cancellations) == 1
    assert cancellations[0]["replayed"] is False
    _assert_cancelled(cancellations[0])
    _assert_cancelled(payload)
    assert payload["replayed"] is True
    rows = _assistant_rows(conversation_id, request_id)
    assert len(rows) == 1
    assert rows[0].id == payload["assistant"]["id"] == cancellations[0]["assistant"]["id"]
    with SessionLocal() as other:
        assert other.scalar(select(func.count()).select_from(RetrievalRecord).where(
            RetrievalRecord.message_id == rows[0].id
        )) == 0


def test_c5_cancel_before_send_replays_without_generating_or_adding_user(db_session, lifecycle, monkeypatch):
    actor, conversation = lifecycle
    request_id = "b12-c5-before-send"
    cancelled = _cancel(actor, db_session, conversation.id, request_id)

    def unexpected_generation(*args):
        pytest.fail("a completed request must not enter generation")

    monkeypatch.setattr(service, "_answer", unexpected_generation)
    payload = service.send_message(actor, db_session, conversation.id, QUESTION, request_id)
    _assert_cancelled(payload)
    assert payload["replayed"] is True
    assert payload["user"] is None
    assert payload["assistant"]["id"] == cancelled["assistant"]["id"]
    with SessionLocal() as other:
        assert other.scalar(select(func.count()).select_from(Message).where(
            Message.conversation_id == conversation.id, Message.request_id == request_id
        )) == 1


def test_c5_completed_answer_wins_late_cancel(db_session, lifecycle):
    actor, conversation = lifecycle
    conversation.scope = "study"
    db_session.commit()
    conversation_id = conversation.id
    request_id = "b12-c5-answer-first"
    answered = service.send_message(actor, db_session, conversation_id, "本月学习情况？", request_id)
    assert answered["assistant"]["answer_status"] == "answered"
    with SessionLocal() as other:
        cancelled = _cancel(actor, other, conversation_id, request_id)
    assert cancelled["replayed"] is True
    assert cancelled["assistant"] == answered["assistant"]
    assert len(_assistant_rows(conversation_id, request_id)) == 1


@pytest.mark.parametrize("status", ["answered", "clarify", "refused", "error", "cancelled"])
def test_c5_cancel_replays_every_existing_terminal_status(db_session, lifecycle, status):
    actor, conversation = lifecycle
    request_id = f"b12-c5-terminal-{status}"
    terminal = Message(
        conversation_id=conversation.id,
        request_id=request_id,
        role="assistant",
        content="原有终态正文" if status != "cancelled" else "",
        answer_status=status,
        reason_code="ORIGINAL_REASON",
    )
    db_session.add(terminal)
    db_session.commit()
    payload = _cancel(actor, db_session, conversation.id, request_id)
    assert payload["replayed"] is True
    assert payload["assistant"]["id"] == terminal.id
    assert payload["assistant"]["answer_status"] == status
    assert payload["assistant"]["content"] == terminal.content
    assert payload["assistant"]["reason_code"] == "ORIGINAL_REASON"
    assert len(_assistant_rows(conversation.id, request_id)) == 1


def test_c5_clarification_is_replayed_by_send_and_cancel_without_new_generation(db_session, lifecycle, monkeypatch):
    actor, conversation = lifecycle
    request_id = "b12-c5-clarify-replay"
    monkeypatch.setattr(service, "_answer", lambda *args: (
        {"status": "clarify", "answer": "请补充年级和院系。", "citation_ids": [], "reason_code": "MISSING_SCOPE_CONDITION"},
        {"scope": "personal", "requires_condition": True},
        [],
    ))
    first = service.send_message(actor, db_session, conversation.id, QUESTION, request_id)
    assert first["assistant"]["answer_status"] == "clarify"

    def unexpected_generation(*args):
        pytest.fail("clarify is already a terminal result")

    monkeypatch.setattr(service, "_answer", unexpected_generation)
    repeated = service.send_message(actor, db_session, conversation.id, QUESTION, request_id)
    cancelled = _cancel(actor, db_session, conversation.id, request_id)
    assert repeated["replayed"] is True
    assert cancelled["replayed"] is True
    assert repeated["assistant"] == cancelled["assistant"] == first["assistant"]
    with SessionLocal() as other:
        assert other.scalar(select(func.count()).select_from(Message).where(
            Message.conversation_id == conversation.id, Message.request_id == request_id
        )) == 2


def test_c6_repeated_cancel_is_idempotent(db_session, lifecycle):
    actor, conversation = lifecycle
    request_id = "b12-c6-idempotent"
    first = _cancel(actor, db_session, conversation.id, request_id)
    second = _cancel(actor, db_session, conversation.id, request_id)
    _assert_cancelled(first)
    _assert_cancelled(second)
    assert first["replayed"] is False
    assert second["replayed"] is True
    assert first["assistant"] == second["assistant"]
    assert len(_assistant_rows(conversation.id, request_id)) == 1


def _race(actor, conversation_id, request_id, *, fail_generation=False):
    barrier = Barrier(2, timeout=5)

    def invoke(kind):
        with SessionLocal() as db:
            connection_id = id(db.connection().connection.driver_connection)
            db.execute(text("PRAGMA busy_timeout=100"))
            if kind == "cancel":
                barrier.wait()
            try:
                if kind == "error":
                    payload = service.send_message(actor, db, conversation_id, QUESTION, request_id)
                else:
                    payload = _cancel(actor, db, conversation_id, request_id)
                return connection_id, payload
            except Exception as exc:
                return connection_id, exc

    def generation_error(*args):
        barrier.wait()
        raise AppError("B12_GENERATION_FAILED", "合成生成失败", 503)

    if fail_generation:
        return invoke, generation_error
    return invoke, None


def _assert_race_result(conversation_id, request_id, outcomes, allowed_statuses):
    assert len({connection_id for connection_id, _ in outcomes}) == 2
    successes = [payload for _, payload in outcomes if isinstance(payload, dict)]
    assert successes
    for _, payload in outcomes:
        if isinstance(payload, Exception):
            assert isinstance(payload, OperationalError), repr(payload)
            assert "locked" in str(payload).lower() or "busy" in str(payload).lower()
    rows = _assistant_rows(conversation_id, request_id)
    assert len(rows) == 1
    assert rows[0].answer_status in allowed_statuses
    assert all(payload["assistant"]["id"] == rows[0].id for payload in successes)
    with SessionLocal() as other:
        assert other.scalar(select(func.count()).select_from(MessageCitation).where(
            MessageCitation.message_id == rows[0].id
        )) == 0


def test_c6_two_independent_sessions_cancel_concurrently_leave_one_terminal(db_session, lifecycle):
    actor, conversation = lifecycle
    conversation_id = conversation.id
    request_id = "b12-c6-concurrent-cancel"
    invoke, _ = _race(actor, conversation_id, request_id)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(invoke, "cancel") for _ in range(2)]
        outcomes = [future.result(timeout=10) for future in futures]
    _assert_race_result(conversation_id, request_id, outcomes, {"cancelled"})


def test_c6_error_and_cancel_race_leave_one_terminal(db_session, lifecycle, monkeypatch):
    actor, conversation = lifecycle
    conversation_id = conversation.id
    request_id = "b12-c6-error-cancel"
    invoke, generation_error = _race(actor, conversation_id, request_id, fail_generation=True)
    monkeypatch.setattr(service, "_answer", generation_error)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(invoke, kind) for kind in ("error", "cancel")]
        outcomes = [future.result(timeout=10) for future in futures]
    _assert_race_result(conversation_id, request_id, outcomes, {"error", "cancelled"})


@pytest.mark.parametrize("request_id", ["", "abc", "x" * 65])
def test_c7_cancel_route_rejects_request_id_outside_4_to_64(client, db_session, lifecycle, request_id):
    actor, conversation = lifecycle
    headers = _login(client, actor)
    response = client.post(
        f"{API}/conversations/{conversation.id}/messages/cancel",
        json={"request_id": request_id},
        headers=headers,
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert _assistant_rows(conversation.id, request_id) == []


@pytest.mark.parametrize("request_id", ["abcd", "x" * 64])
def test_c7_cancel_route_accepts_exact_request_id_boundaries(client, db_session, lifecycle, request_id):
    actor, conversation = lifecycle
    headers = _login(client, actor)
    response = client.post(
        f"{API}/conversations/{conversation.id}/messages/cancel",
        json={"request_id": request_id},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    _assert_cancelled(response.json())
    assert response.json()["replayed"] is False
    assert len(_assistant_rows(conversation.id, request_id)) == 1


@pytest.mark.parametrize("target", ["foreign", "missing", "deleted"])
def test_c7_cancel_route_hides_inaccessible_conversations(client, db_session, lifecycle, target):
    actor, conversation = lifecycle
    if target == "foreign":
        other = User(username="b12-foreign", password_hash="unused", role="student", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
        db_session.add(other)
        db_session.flush()
        protected = Conversation(user_id=other.id, scope="personal", title="不属于当前学生")
        db_session.add(protected)
        db_session.commit()
        target_id = protected.id
    elif target == "deleted":
        conversation.deleted_at = conversation.created_at
        db_session.commit()
        target_id = conversation.id
    else:
        target_id = conversation.id + 100000
    headers = _login(client, actor)
    response = client.post(
        f"{API}/conversations/{target_id}/messages/cancel",
        json={"request_id": "b12-c7-hidden"},
        headers=headers,
    )
    assert response.status_code == 404, response.text
    assert response.json()["code"] == "NOT_FOUND"
    assert _assistant_rows(target_id, "b12-c7-hidden") == []


def test_stage2_app_error_preserves_committed_user_and_creates_replayable_error(db_session, lifecycle, monkeypatch):
    actor, conversation = lifecycle
    conversation_id = conversation.id
    request_id = "b12-stage2-error"

    def fail_generation(*args):
        with SessionLocal() as other:
            user = other.scalar(select(Message).where(
                Message.conversation_id == conversation_id,
                Message.request_id == request_id,
                Message.role == "user",
            ))
            assert user is not None
        raise AppError("B12_GENERATION_FAILED", "合成生成失败", 503)

    monkeypatch.setattr(service, "_answer", fail_generation)
    first = service.send_message(actor, db_session, conversation_id, QUESTION, request_id)
    assert first["assistant"]["answer_status"] == "error"
    assert first["assistant"]["reason_code"] == "B12_GENERATION_FAILED"
    assert first["assistant"]["content"] == ""
    assert first["assistant"]["citations"] == []
    assert first["user"]["content"] == QUESTION
    second = service.send_message(actor, db_session, conversation_id, QUESTION, request_id)
    assert second["replayed"] is True
    assert second["assistant"] == first["assistant"]
    assert len(_assistant_rows(conversation_id, request_id)) == 1


def test_stage2_unexpected_error_still_creates_terminal_message(db_session, lifecycle, monkeypatch):
    actor, conversation = lifecycle
    request_id = "b12-stage2-unexpected"

    def fail_generation(*args):
        raise RuntimeError("synthetic private generation detail")

    monkeypatch.setattr(service, "_answer", fail_generation)
    payload = service.send_message(actor, db_session, conversation.id, QUESTION, request_id)
    assert payload["assistant"]["answer_status"] == "error"
    assert payload["assistant"]["reason_code"] == "GENERATION_ERROR"
    assert payload["assistant"]["content"] == ""
    assert payload["assistant"]["citations"] == []
    assert "synthetic private generation detail" not in json.dumps(payload)
    assert len(_assistant_rows(conversation.id, request_id)) == 1


def test_revalidation_holds_sqlite_write_lock_before_reading_source(db_session, lifecycle, monkeypatch, b01_db_path):
    actor, conversation = lifecycle
    source = _source(db_session, actor.user_id)
    evidence = [_evidence(source)]
    state = {"generated": False, "inserted": False, "checked": 0}
    original_get = db_session.get

    def generate(*args):
        state["generated"] = True
        return _generated(evidence)

    def get_with_lock_probe(entity, ident, *args, **kwargs):
        if entity is DocumentVersion and state["generated"] and not state["inserted"]:
            with closing(sqlite3.connect(str(b01_db_path), timeout=0.05)) as other:
                with pytest.raises(sqlite3.OperationalError, match="locked|busy"):
                    other.execute("UPDATE study_task SET title=title WHERE owner_id=?", (actor.user_id,))
            state["checked"] += 1
        return original_get(entity, ident, *args, **kwargs)

    def before_execute(connection, cursor, statement, parameters, context, executemany):
        normalized = statement.lower().replace('"', "").strip()
        if state["generated"] and normalized.startswith("insert into message "):
            state["inserted"] = True

    monkeypatch.setattr(service, "_answer", generate)
    monkeypatch.setattr(db_session, "get", get_with_lock_probe)
    event.listen(engine, "before_cursor_execute", before_execute)
    try:
        payload = service.send_message(actor, db_session, conversation.id, QUESTION, "b12-lock-before-source")
    finally:
        event.remove(engine, "before_cursor_execute", before_execute)
    assert payload["assistant"]["answer_status"] == "answered"
    assert state["checked"] >= 1


def test_busy_after_revalidation_retries_entire_transaction_and_reads_new_source_state(db_session, lifecycle, monkeypatch):
    actor, conversation = lifecycle
    source = _source(db_session, actor.user_id)
    version_id = source[1].id
    evidence = [_evidence(source)]
    state = {"generated": False, "begins": 0, "injected": False}

    def generate(*args):
        state["generated"] = True
        return _generated(evidence)

    def before_execute(connection, cursor, statement, parameters, context, executemany):
        normalized = statement.lower().replace('"', "").strip()
        if not state["generated"]:
            return
        if normalized == "begin immediate":
            state["begins"] += 1
            if state["begins"] == 2:
                with SessionLocal() as other:
                    other.execute(update(DocumentVersion).where(DocumentVersion.id == version_id).values(status="withdrawn"))
                    other.commit()
        elif normalized.startswith("insert into message ") and not state["injected"]:
            state["injected"] = True
            raise OperationalError(statement, parameters, sqlite3.OperationalError("database is locked"))

    monkeypatch.setattr(service, "_answer", generate)
    event.listen(engine, "before_cursor_execute", before_execute)
    try:
        payload = service.send_message(actor, db_session, conversation.id, QUESTION, "b12-busy-revalidate")
    finally:
        event.remove(engine, "before_cursor_execute", before_execute)

    assert state["injected"] is True
    assert state["begins"] == 2
    assert payload["assistant"]["answer_status"] == "refused"
    assert payload["assistant"]["reason_code"] == "SOURCE_UNAVAILABLE"
    assert payload["assistant"]["content"] == ""
    assert payload["assistant"]["citations"] == []
    with SessionLocal() as other:
        assert other.scalar(select(func.count()).select_from(RetrievalRecord).where(
            RetrievalRecord.message_id == payload["assistant"]["id"]
        )) == 1


@pytest.mark.parametrize("error_text,expected_attempts", [("database is locked", 5), ("disk I/O error", 1)])
def test_writer_retries_busy_at_most_five_times_and_propagates_other_errors(
    db_session, lifecycle, error_text, expected_attempts
):
    actor, conversation = lifecycle
    conversation_id = conversation.id
    request_id = "b12-writer-retry-limit"
    attempts = []

    def fail_begin(connection, cursor, statement, parameters, context, executemany):
        if statement.strip().upper() == "BEGIN IMMEDIATE":
            attempts.append(statement)
            raise OperationalError(statement, parameters, sqlite3.OperationalError(error_text))

    event.listen(engine, "before_cursor_execute", fail_begin)
    try:
        with pytest.raises(OperationalError, match=error_text):
            _cancel(actor, db_session, conversation_id, request_id)
    finally:
        event.remove(engine, "before_cursor_execute", fail_begin)
    assert len(attempts) == expected_attempts
    assert _assistant_rows(conversation_id, request_id) == []


def test_non_sqlite_writer_fails_explicitly_before_begin_immediate(db_session, lifecycle, monkeypatch):
    actor, conversation = lifecycle
    conversation_id = conversation.id
    request_id = "b12-dialect-guard"
    statements = []

    def record_statement(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement.strip().upper())

    event.listen(engine, "before_cursor_execute", record_statement)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(engine.dialect, "name", "mysql")
            with pytest.raises(RuntimeError, match="SQLite|sqlite"):
                _cancel(actor, db_session, conversation_id, request_id)
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)
    assert "BEGIN IMMEDIATE" not in statements
    assert _assistant_rows(conversation_id, request_id) == []


def test_c10_lifecycle_uses_existing_35_table_schema_and_head(db_session):
    tables = set(inspect(engine).get_table_names())
    assert "alembic_version" in tables
    assert len(tables - {"alembic_version"}) == 45
    assert db_session.execute(text("SELECT version_num FROM alembic_version")).scalars().all() == [
        "0015_remove_community"
    ]


@pytest.fixture
def c11_sources(db_session, lifecycle, b01_files_dir):
    actor, conversation = lifecycle
    sources = [
        _source(db_session, actor.user_id, title=f"c11合成资料{number}")
        for number in range(3)
    ]
    for number, source in enumerate(sources):
        path = b01_files_dir / f"c11-source-{number}.md"
        path.write_text(SOURCE_TEXT, encoding="utf-8")
        source[1].file_path = str(path)
    db_session.commit()
    return actor, conversation.id, sources


def _c11_send_with_real_delete(actor, db, conversation_id, request_id, deleted_source, *, after_delete=None):
    from app.knowledge import service as knowledge

    document_id, version_id = deleted_source[0].id, deleted_source[1].id
    setter = _setter()

    def delete_from_independent_session():
        with SessionLocal() as deleting:
            knowledge.delete_personal_document(actor, deleting, document_id, None)
            if after_delete is not None:
                after_delete(deleting)
            deleting.commit()

    setter(delete_from_independent_session)
    try:
        return service.send_message(actor, db, conversation_id, QUESTION, request_id)
    finally:
        setter(None)
        with SessionLocal() as verifying:
            assert verifying.scalar(select(func.count()).select_from(DocumentChunk).where(
                DocumentChunk.version_id == version_id
            )) == 0


def _c11_assert_persisted(conversation_id, request_id, payload, live_chunk_ids, citation_chunk_ids, snapshot):
    with SessionLocal() as verifying:
        messages = verifying.scalars(select(Message).where(
            Message.conversation_id == conversation_id,
            Message.request_id == request_id,
            Message.role == "assistant",
        )).all()
        assert len(messages) == 1
        assert messages[0].id == payload["assistant"]["id"]
        assert json.loads(messages[0].query_snapshot_json) == snapshot
        citations = verifying.scalars(select(MessageCitation).where(
            MessageCitation.message_id == messages[0].id
        )).all()
        assert len(citations) == len(citation_chunk_ids)
        assert {citation.chunk_id for citation in citations} == citation_chunk_ids
        records = verifying.scalars(select(RetrievalRecord).where(
            RetrievalRecord.message_id == messages[0].id
        )).all()
        assert len(records) == len(live_chunk_ids)
        assert {record.chunk_id for record in records} == live_chunk_ids
        assert all(record.chunk_id in live_chunk_ids for record in records)


@pytest.mark.parametrize("source_outcome", ["deleted", "not_found"])
def test_c11_deleted_cited_chunk_refuses_and_keeps_only_live_retrieval(
    db_session, c11_sources, monkeypatch, source_outcome
):
    actor, conversation_id, sources = c11_sources
    deleted, surviving, unused = sources
    evidence = [_evidence(deleted), _evidence(surviving, 2)]
    generated = _generated(evidence)
    monkeypatch.setattr(service, "_answer", lambda *args: generated)
    live_chunk_ids = {surviving[2].id}
    after_delete = None
    if source_outcome == "not_found":
        other = User(username="c11-other-owner", password_hash="unused", role="student", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
        db_session.add(other)
        db_session.commit()
        other_id, document_id = other.id, deleted[0].id

        def after_delete(deleting):
            deleting.execute(update(Document).where(Document.id == document_id).values(owner_id=other_id))

    request_id = f"b12-c11-cited-{source_outcome}"
    payload = _c11_send_with_real_delete(
        actor, db_session, conversation_id, request_id, deleted, after_delete=after_delete
    )
    assert payload["replayed"] is False
    assert payload["assistant"]["answer_status"] == "refused"
    assert payload["assistant"]["reason_code"] == "SOURCE_UNAVAILABLE"
    assert payload["assistant"]["content"] == ""
    assert payload["assistant"]["citations"] == []
    _c11_assert_persisted(conversation_id, request_id, payload, live_chunk_ids, set(), generated[1])


def test_c11_deleted_uncited_chunk_refuses_and_preserves_two_live_retrievals(
    db_session, c11_sources, monkeypatch
):
    actor, conversation_id, sources = c11_sources
    cited, deleted, surviving = sources
    evidence = [_evidence(cited), _evidence(deleted, 2), _evidence(surviving, 3)]
    generated = _generated(evidence)
    monkeypatch.setattr(service, "_answer", lambda *args: generated)
    cited_chunk_id = cited[2].id
    deleted_chunk_id = deleted[2].id
    live_chunk_ids = {cited_chunk_id, surviving[2].id}
    request_id = "b12-c11-uncited-deleted"
    payload = _c11_send_with_real_delete(actor, db_session, conversation_id, request_id, deleted)
    assert payload["replayed"] is False
    assert payload["assistant"]["answer_status"] == "refused"
    assert payload["assistant"]["reason_code"] == "SOURCE_UNAVAILABLE"
    assert payload["assistant"]["content"] == "" and payload["assistant"]["citations"] == []
    _c11_assert_persisted(conversation_id, request_id, payload, live_chunk_ids, set(), generated[1])
    with SessionLocal() as verifying:
        assert verifying.scalar(select(func.count()).select_from(RetrievalRecord).where(
            RetrievalRecord.chunk_id == deleted_chunk_id
        )) == 0


@pytest.mark.parametrize("answer_status", ["clarify", "refused"])
def test_c11_empty_citations_still_filter_deleted_evidence(db_session, c11_sources, monkeypatch, answer_status):
    actor, conversation_id, sources = c11_sources
    deleted, surviving, unused = sources
    evidence = [_evidence(deleted), _evidence(surviving, 2)]
    snapshot = {"scope": "personal", "case": "empty-citations"}
    generated = (
        {"status": answer_status, "answer": "保留原终态正文", "citation_ids": [], "reason_code": "ORIGINAL"},
        snapshot,
        evidence,
    )
    monkeypatch.setattr(service, "_answer", lambda *args: generated)
    live_chunk_ids = {surviving[2].id}
    request_id = f"b12-c11-empty-citations-{answer_status}"
    payload = _c11_send_with_real_delete(actor, db_session, conversation_id, request_id, deleted)
    assert payload["assistant"]["answer_status"] == "refused"
    assert payload["assistant"]["reason_code"] == "SOURCE_UNAVAILABLE"
    assert payload["assistant"]["content"] == "" and payload["assistant"]["citations"] == []
    _c11_assert_persisted(conversation_id, request_id, payload, live_chunk_ids, set(), snapshot)


def test_c11_missing_cited_chunk_refuses_even_when_version_remains_usable(db_session, c11_sources, monkeypatch):
    from sqlalchemy import delete

    actor, conversation_id, sources = c11_sources
    deleted, surviving, unused = sources
    evidence = [_evidence(deleted), _evidence(surviving, 2)]
    generated = _generated(evidence)
    monkeypatch.setattr(service, "_answer", lambda *args: generated)
    deleted_chunk_id, version_id = deleted[2].id, deleted[1].id
    live_chunk_ids = {surviving[2].id}
    setter = _setter()

    def delete_chunk_only():
        with SessionLocal() as deleting:
            deleting.execute(delete(DocumentChunk).where(DocumentChunk.id == deleted_chunk_id))
            deleting.commit()

    setter(delete_chunk_only)
    request_id = "b12-c11-cited-chunk-only"
    try:
        payload = service.send_message(actor, db_session, conversation_id, QUESTION, request_id)
    finally:
        setter(None)
        with SessionLocal() as verifying:
            assert verifying.get(DocumentChunk, deleted_chunk_id) is None
            assert verifying.get(DocumentVersion, version_id).status == "ready"
            assert verifying.get(Document, deleted[0].id).status == "active"
    assert payload["assistant"]["answer_status"] == "refused"
    assert payload["assistant"]["reason_code"] == "SOURCE_UNAVAILABLE"
    assert payload["assistant"]["content"] == ""
    _c11_assert_persisted(conversation_id, request_id, payload, live_chunk_ids, set(), generated[1])
