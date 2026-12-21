"""M4-B2 privacy and HTTP integration on isolated synthetic data only."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from sqlalchemy import event, select

from tests.owner_support import Actor
from app.auth.service import hash_password, require_actor
from app.core.db import engine
from app.core.errors import AppError
from app.db.models import (CitationClickLog, Conversation, Document, DocumentChunk,
                           DocumentVersion, EvalCandidate, Feedback, Message,
                           MessageCitation, User, UserLlmSetting)
from app.privacy import routes as privacy

PASSWORD = "m4b2-synthetic-privacy-2026"
API = "/api/v1"
STATES = ("draft", "needs_review", "labelled", "approved", "rejected", "exporting",
          "export_failed", "exported", "retracted")


@pytest.fixture(autouse=True)
def private_exports(tmp_path, monkeypatch):
    target = tmp_path / "eval"
    monkeypatch.setenv("EVAL_EXPORT_DIR", str(target))
    return target


@pytest.fixture
def graph(db_session):
    db = db_session
    user = User(username="m4b2-privacy", display_name="合成主体", role="student",
                password_hash=hash_password(PASSWORD), school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    admin = User(username="m4b2-privacy-admin", display_name="合成管理员", role="admin",
                 password_hash="unused", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add_all([user, admin])
    db.flush()
    conversation = Conversation(user_id=user.id, scope="campus", title="合成问题")
    db.add(conversation)
    db.flush()
    question = Message(conversation_id=conversation.id, role="user", content="合成问题")
    answer = Message(conversation_id=conversation.id, role="assistant", answer_status="refused",
                     reason_code="NO_EVIDENCE", content="合成拒答")
    db.add_all([question, answer])
    db.flush()
    document = Document(title="合成公开资料", scope="campus", school_id=3442, status="active")
    db.add(document)
    db.flush()
    version = DocumentVersion(document_id=document.id, version_no=1, status="published", build_state="ready")
    db.add(version)
    db.flush()
    chunk = DocumentChunk(version_id=version.id, chunk_index=0, content="合成正文")
    db.add(chunk)
    db.flush()
    citation = MessageCitation(message_id=answer.id, chunk_id=chunk.id, version_id=version.id, citation_no=1)
    db.add(citation)
    db.flush()
    click = CitationClickLog(citation_id=citation.id, answer_message_id=answer.id, user_id=user.id)
    feedback = Feedback(message_id=answer.id, user_id=user.id, rating="down")
    db.add_all([click, feedback])
    db.commit()

    def actor(row):
        return Actor(row.id, row.role, 0, row.status, row.username, row.display_name, "", "", row.school_id)
    return db, user, admin, actor(user), actor(admin), conversation, question, answer, feedback


def candidate(db, user, answer, feedback, status, *, batch=None, index=0):
    row = EvalCandidate(source_type="feedback", source_user_id=user.id,
                        source_message_id=answer.id, source_feedback_id=feedback.id,
                        school_id=3442, school_scope_id=3442,
                        question_redacted=f"合成脱敏问题{index}", normalized_question=f"合成问题{index}",
                        dedup_key=hashlib.sha256(str(index).encode()).hexdigest(), status=status,
                        export_batch=batch)
    db.add(row)
    db.flush()
    return row


def purge(actor, db, scopes=None):
    return privacy.delete_request(privacy.DeleteInput(confirm=True,
                                                     scopes=scopes or ["conversations"]), actor, db)


def test_privacy_erases_clicks_and_all_nine_candidate_source_states(graph, private_exports):
    db, user, _, actor, _, conversation, _, answer, feedback = graph
    ids = {state: candidate(db, user, answer, feedback, state, index=i).id
           for i, state in enumerate(STATES)}
    db.commit()
    result = purge(actor, db)
    assert result["ok"]
    db.expire_all()
    assert list(db.scalars(select(CitationClickLog))) == []
    for state in STATES[:5]:
        assert db.get(EvalCandidate, ids[state]) is None
    for state in STATES[5:]:
        row = db.get(EvalCandidate, ids[state])
        assert row.status == "retracted"
        assert (row.source_user_id, row.source_message_id, row.source_feedback_id) == (None, None, None)
    assert db.get(Conversation, conversation.id).deleted_at is not None
    assert db.get(User, user.id) is not None


def test_privacy_statement_order_clicks_candidates_conversation_settings(graph):
    db, user, _, actor, _, _, _, answer, feedback = graph
    candidate(db, user, answer, feedback, "draft")
    db.add(UserLlmSetting(user_id=user.id))
    db.commit()
    statements = []

    def record(conn, cursor, statement, params, context, many):
        normalized = " ".join(statement.lower().split())
        if normalized.startswith(("update ", "delete ")):
            statements.append(normalized)
    event.listen(engine, "before_cursor_execute", record)
    try:
        purge(actor, db)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    positions = [next(i for i, text in enumerate(statements) if needle in text)
                 for needle in ("delete from citation_click_log", "delete from eval_candidate",
                                "update conversation", "delete from user_llm_setting")]
    assert positions == sorted(positions)


def test_privacy_db_failure_rolls_back_click_candidate_and_conversation(graph, monkeypatch, private_exports):
    db, user, _, actor, _, conversation, _, answer, feedback = graph
    ident = candidate(db, user, answer, feedback, "exported").id
    db.commit()
    before = {p.name: p.read_bytes() for p in private_exports.glob("*") if p.is_file() and p.name != ".export.lock"}

    def fail(*args):
        raise RuntimeError("synthetic rollback")
    monkeypatch.setattr(privacy, "_invalidate_mutations", fail)
    with pytest.raises(RuntimeError, match="synthetic rollback"):
        purge(actor, db)
    db.expire_all()
    assert db.scalar(select(CitationClickLog.id)) is not None
    assert db.get(EvalCandidate, ident).status == "exported"
    assert db.get(Conversation, conversation.id).deleted_at is None
    assert before == {p.name: p.read_bytes() for p in private_exports.glob("*") if p.is_file() and p.name != ".export.lock"}


def test_failed_batch_privacy_clears_manifest_file_and_rebuilds_retractions(graph, private_exports):
    from app.admin import eval_candidates as ev
    db, user, _, actor, _, _, _, answer, feedback = graph
    bid = "20261201T000000Z-abcdef"
    ident = candidate(db, user, answer, feedback, "export_failed", batch=bid).id
    db.commit()
    private_exports.mkdir(parents=True, exist_ok=True)
    old = private_exports / f"batch-{bid}.jsonl"
    old.write_bytes(b"synthetic obsolete batch\n")
    manifest = {bid: {"batch_id": bid, "filename": old.name, "sha256": hashlib.sha256(old.read_bytes()).hexdigest(),
                      "count": 1, "status": "quarantined", "created_at": "2026-12-01T00:00:00Z"}}
    (private_exports / "batches.json").write_text(json.dumps(manifest), encoding="utf-8")
    purge(actor, db)
    db.expire_all()
    assert db.get(EvalCandidate, ident).status == "retracted"
    assert json.loads((private_exports / "batches.json").read_text())[bid]["status"] == "cleared"
    assert not old.exists()
    entries = [json.loads(line) for line in (private_exports / "retractions.jsonl").read_text().splitlines()]
    assert len(entries) == 1 and ident in entries[0].values()
    with pytest.raises(AppError) as error:
        ev.download_export(db, bid, private_exports)
    assert (error.value.status_code, error.value.code) == (410, "EXPORT_BATCH_QUARANTINED")


def test_other_privacy_scope_does_not_touch_conversation_candidates(graph):
    db, user, _, actor, _, conversation, _, answer, feedback = graph
    ident = candidate(db, user, answer, feedback, "approved").id
    db.commit()
    purge(actor, db, ["academics"])
    db.expire_all()
    assert db.get(EvalCandidate, ident).status == "approved"
    assert db.scalar(select(CitationClickLog.id)) is not None
    assert db.get(Conversation, conversation.id).deleted_at is None


def test_privacy_holds_export_lock_through_authoritative_db_mutation(graph, monkeypatch, private_exports):
    from app.admin import eval_candidates as ev
    db, user, _, actor, _, _, _, answer, feedback = graph
    candidate(db, user, answer, feedback, "exported")
    db.commit()
    original = ev.retract_candidates_for_user

    def locked_retract(db, uid):
        ev._require_lock(private_exports)
        return original(db, uid)
    monkeypatch.setattr(ev, "retract_candidates_for_user", locked_retract)
    assert purge(actor, db)["ok"]


def test_postcommit_cleanup_failure_stays_undownloadable_and_startup_recovers(graph, monkeypatch, private_exports):
    from app.admin import eval_candidates as ev
    db, user, _, actor, _, _, _, answer, feedback = graph
    bid = "20261201T000000Z-abc123"
    ident = candidate(db, user, answer, feedback, "export_failed", batch=bid).id
    db.commit()
    private_exports.mkdir(parents=True, exist_ok=True)
    path = private_exports / f"batch-{bid}.jsonl"
    path.write_bytes(b"synthetic obsolete\n")
    manifest = {bid: {"batch_id": bid, "filename": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                      "count": 1, "status": "quarantined", "created_at": "2026-12-01T00:00:00Z"}}
    (private_exports / "batches.json").write_text(json.dumps(manifest), encoding="utf-8")
    original = ev.finalize_privacy_retractions

    def fail(*args):
        raise OSError("synthetic postcommit file failure")
    monkeypatch.setattr(ev, "finalize_privacy_retractions", fail)
    with pytest.raises(OSError, match="postcommit"):
        purge(actor, db)
    db.expire_all()
    assert db.get(EvalCandidate, ident).status == "retracted"
    with pytest.raises(AppError) as error:
        ev.download_export(db, bid, private_exports)
    assert error.value.status_code == 410
    monkeypatch.setattr(ev, "finalize_privacy_retractions", original)
    with ev.export_lock(private_exports):
        ev.recover_pending_exports(db, private_exports)
    assert not path.exists()
    assert json.loads((private_exports / "batches.json").read_text())[bid]["status"] == "cleared"


def test_export_file_failure_preserves_committed_generation(graph, monkeypatch):
    from app.admin import eval_candidates as ev
    db, user, _, actor, *_ = graph
    before = user.workspace_generation
    def fail(*args):
        raise OSError('synthetic retractions write failure')
    monkeypatch.setattr(ev, 'finalize_privacy_retractions', fail)
    with pytest.raises(OSError, match='retractions'):
        purge(actor, db)
    db.expire_all()
    assert db.get(User, user.id).workspace_generation == before + 1


def test_account_erasure_retracts_candidates_before_deleting_user(graph):
    db, user, _, actor, _, _, _, answer, feedback = graph
    uid = user.id
    ident = candidate(db, user, answer, feedback, "exported").id
    db.commit()
    privacy.delete_request(privacy.DeleteInput(confirm=True, scopes=sorted(privacy.DELETE_SCOPES)), actor, db)
    db.expire_all()
    assert db.get(User, uid) is not None
    row = db.get(EvalCandidate, ident)
    assert row is not None and row.status == "retracted"
    assert (row.source_user_id, row.source_message_id, row.source_feedback_id) == (None, None, None)


def test_account_erasure_retains_failed_file_cleanup_for_retry(graph, monkeypatch):
    from app.core.storage import storage
    from app.knowledge import service as knowledge
    import asyncio
    db, user, _, actor, *_ = graph
    doc = Document(title="合成待清理资料", scope="personal", owner_id=user.id, status="active")
    db.add(doc)
    db.flush()
    key = storage.put_bytes(b"synthetic disposable content", suffix=".txt")
    version = DocumentVersion(document_id=doc.id, version_no=1, status="ready", file_path=key)
    db.add(version)
    db.commit()
    vid, uid = version.id, user.id
    original = storage.delete
    monkeypatch.setattr(storage, "delete", lambda key: "failed")
    result = privacy.delete_request(privacy.DeleteInput(confirm=True, scopes=sorted(privacy.DELETE_SCOPES)), actor, db)
    assert result["failed_files"] == 1
    db.expire_all()
    assert db.get(User, uid) is not None
    tombstone = db.get(DocumentVersion, vid)
    assert tombstone is not None and tombstone.status == "deleted" and tombstone.file_path == key
    monkeypatch.setattr(storage, "delete", original)
    assert asyncio.run(knowledge.reap_deleted_document_files({}))["failed"] == 0
    db.expire_all()
    assert db.get(DocumentVersion, vid).file_path == ""
    assert not storage.resolve(key).exists()


def test_admin_detail_feedback_hide_deleted_and_pending(graph):
    from app.admin import routes as admin
    db, _, _, actor, _, conversation, _, answer, feedback = graph
    answer.reason_code = "rag_pending"
    db.commit()
    detail = admin.get_conversation(conversation.id, actor, db)
    assert answer.id not in [item["id"] for item in detail["messages"]]
    assert admin.list_feedback(actor=actor, db=db)["total"] == 0
    with pytest.raises(AppError) as pending:
        admin.patch_feedback(feedback.id, admin.FeedbackPatch(status="processing"), actor, db)
    assert pending.value.status_code == 404
    conversation.deleted_at = conversation.created_at
    db.commit()
    with pytest.raises(AppError) as error:
        admin.get_conversation(conversation.id, actor, db)
    assert error.value.status_code == 404


def test_admin_detail_excludes_real_split_pending_role(graph):
    from app.admin import routes as admin
    db, _, _, actor, _, conversation, *_ = graph
    pending = Message(conversation_id=conversation.id, role="rag_pending", content="internal ticket snapshot")
    db.add(pending)
    db.commit()
    assert pending.id not in [row["id"] for row in admin.get_conversation(conversation.id, actor, db)["messages"]]


def test_admin_candidate_http_full_lifecycle_and_rbac(client, graph):
    from app.main import app
    _, _, _, student, admin, *_ = graph
    admin = student
    app.dependency_overrides[require_actor] = lambda: student
    try:
        app.dependency_overrides[require_actor] = lambda: admin
        response = client.post(API + "/admin/eval-candidates", json={"question": "校园奖学金如何申报？", "school_id": 3442})
        assert response.status_code == 200, response.text
        item = response.json()
        assert item["status"] == "draft"
        for status, extra in (("labelled", {"expected_status": "refused", "expected_reason_code": "NO_EVIDENCE"}),
                              ("approved", {})):
            response = client.patch(API + f'/admin/eval-candidates/{item["id"]}',
                                    json={"status": status, "expected_version": item["version"], **extra})
            assert response.status_code == 200, response.text
            item = response.json()
        exported = client.post(API + "/admin/eval-candidates/export", json={"school_id": 3442})
        assert exported.status_code == 200, exported.text
        result = exported.json()
        assert result["exported_count"] == 1
        download = client.get(API + f'/admin/eval-candidates/exports/{result["batch_id"]}/download')
        assert download.status_code == 200
        assert "application/x-ndjson" in download.headers["content-type"]
        assert "attachment" in download.headers["content-disposition"]
        assert json.loads(download.content)["expected_status"] == "refused"
        assert client.delete(API + f'/admin/eval-candidates/{item["id"]}').status_code == 409
    finally:
        app.dependency_overrides.clear()


def test_admin_new_routes_enforce_platform_admin_and_query_bounds(client, graph):
    from app.main import app
    db, _, _, student, admin, *_ = graph
    admin = student
    app.dependency_overrides[require_actor] = lambda: student
    try:
        for path in ("/admin/rag-metrics", "/admin/eval-candidates", "/admin/knowledge-gaps"):
            assert client.get(API + path).status_code == 200
        app.dependency_overrides[require_actor] = lambda: admin
        assert client.get(API + "/admin/rag-metrics?days=0").status_code == 422
        assert client.get(API + "/admin/rag-metrics?days=91").status_code == 422
        assert client.get(API + "/admin/knowledge-gaps?days=0").status_code == 422
        assert client.get(API + "/admin/eval-candidates").status_code == 200
        assert client.get(API + "/admin/rag-metrics?days=14").status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_corrupt_manifest_startup_keeps_api_available_without_mutations(private_exports, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app
    private_exports.mkdir(parents=True, exist_ok=True)
    damaged = private_exports / "batches.json"
    damaged.write_bytes(b'{"broken":')
    orphan = private_exports / "batch-20261201T000000Z-abcabc.jsonl"
    orphan.write_bytes(b"must remain\n")
    before = {p.name: p.read_bytes() for p in private_exports.iterdir()}
    application = create_app(startup_context={'port': 8000, 'testing': True, 'allow_create': True, 'demo': False})
    with TestClient(application, base_url='http://127.0.0.1:8000') as test_client:
        assert test_client.get("/health/live").status_code == 200
        assert test_client.get("/health/ready").status_code == 200
        assert application.state.export_subsystem_degraded is True
    assert all((private_exports / name).read_bytes() == data for name, data in before.items())


def test_export_download_corruption_fail_closed_then_live_repair(client, graph, private_exports):
    from app.main import app
    _, _, _, _, admin, *_ = graph
    private_exports.mkdir(parents=True, exist_ok=True)
    manifest = private_exports / "batches.json"
    manifest.write_bytes(b"[bad manifest")
    app.dependency_overrides[require_actor] = lambda: admin
    try:
        for method, path in (("post", "/admin/eval-candidates/export"),
                             ("get", "/admin/eval-candidates/exports/20261201T000000Z-abcdef/download")):
            response = getattr(client, method)(API + path)
            assert response.status_code == 503
            assert response.json()["code"] == "EXPORT_MANIFEST_CORRUPTED"
        assert manifest.read_bytes() == b"[bad manifest"
        manifest.write_text("{}", encoding="utf-8")
        response = client.post(API + "/admin/eval-candidates/export")
        assert response.status_code == 200
        assert response.json()["exported_count"] == 0
    finally:
        app.dependency_overrides.clear()
