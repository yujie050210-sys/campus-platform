"""0017 HTTP and transaction tests, using synthetic passages only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import hashlib
import json
from threading import Barrier

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.conversations import assembly, service, turns
from app.core import idempotency
from app.core.clock import iso
from app.core.db import Base, SessionLocal
from app.core.resource_limits import generation_limiter
from app.db.models import (CitationClickLog, Conversation, ConversationTurn, Document, DocumentChunk,
                           DocumentSection, DocumentVersion, Message, MessageCitation, MutationRecord,
                           Project, School, User, UserLlmSetting)
from app.privacy.routes import _EXPORT_SECTION_KEYS
from app.rag.embedding import HashEmbeddingProvider
from tests.test_projects import CONVERSATIONS, PROJECTS, create, intent, replace, seed_file

API = "/api/v1"
QUESTION = "合成课程申请需要提交什么材料"
PASSAGE = "合成课程申请需要提交什么材料？申请需要提交课程表。"


def conversation(client, pid):
    response = client.post(CONVERSATIONS, json={"scope": "project", "context_mode": "per_turn", "project_id": pid})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def session_source(db, cid, body="合成消息"):
    db.add(Message(conversation_id=cid, role="user", content=body))
    db.commit()
    return {"kind": "session", "source_id": str(cid), "version": iso(db.get(Conversation, cid).last_message_at)}


def document(db, *, batch=None, owner=None, body=PASSAGE):
    v = seed_file(db, "合成资料", school_id=None if owner else 3442, owner_id=owner, batch=batch,
                  build_state="succeeded", chunk_count=1)
    section = DocumentSection(version_id=v.id, section_index=0, content=body, char_count=len(body))
    db.add(section)
    db.flush()
    db.add(DocumentChunk(version_id=v.id, section_id=section.id, content=body, chunk_index=0,
                         embedding_json=json.dumps(HashEmbeddingProvider().embed([body])[0])))
    db.commit()
    return v


def database_state():
    with SessionLocal() as db:
        return {table.name: db.execute(select(table).order_by(*table.primary_key)).all()
                for table in Base.metadata.sorted_tables}


def error(result, status, code):
    assert result.status_code == status, result.text
    assert result.json()["code"] == code
    assert set(result.json()) == {"code", "message", "request_id", "detail"}


class Model:
    model = "test-turn"

    def __init__(self):
        self.calls = []
        self.answer = "请提交课程表。[1]"
        self.hook = lambda: None

    def generate(self, system, user):
        self.calls.append(user)
        self.hook()
        return self.answer


@pytest.fixture
def scene(client, owner_headers, db_session, monkeypatch):
    generation_limiter.reset()
    model = Model()
    monkeypatch.setattr(service, "_generation_provider", lambda _: model)
    pid = create(client)["id"]
    cid = conversation(client, pid)
    src = conversation(client, pid)
    source = session_source(db_session, src)
    url = f"{CONVERSATIONS}/{cid}/turns?project_id={pid}"
    body = {"content": QUESTION, "expected_revision": 1, "client_request_id": "turn-0001", "sources": [source]}
    return client, db_session, model, pid, cid, url, body


@pytest.mark.parametrize("scope", ["campus", "study", "personal"])
def test_A01_A02_A03_A04_T01_existing_receipts(client, owner_headers, db_session, scope):
    pid = create(client)["id"]
    other = create(client, "其他")["id"]
    body = {"project_id": pid, "context_mode": "per_turn", "title": "存量"}
    old = Conversation(user_id=client.app.state.binding.owner_id, project_id=pid, context_mode="per_turn",
                       scope=scope, title=body["title"])
    db_session.add(old)
    db_session.flush()
    key = {"X-Idempotency-Key": "old-creation"}
    data = {"scope": scope, "context_mode": "per_turn", "title": body["title"]}
    idempotency.finish(db_session, "old-creation", old.user_id, "conversation.create", data,
                       {"id": old.id, "scope": scope}, target=f"project:{pid}")
    db_session.commit()
    before = database_state()
    for alias in ({}, {"scope": "campus"}, {"scope": "study"}, {"scope": "personal"}, {"scope": "project"}):
        result = client.post(CONVERSATIONS, json=body | alias, headers=key)
        assert (result.json()["id"], result.json()["scope"]) == (old.id, "project")
    for change in ({"title": "不同"}, {"project_id": other}):
        error(client.post(CONVERSATIONS, json=body | change, headers=key), 409, "MUTATION_KEY_CONFLICT")
    error(client.post(CONVERSATIONS, json={"title": "存量", "scope": scope}, headers=key),
          409, "MUTATION_KEY_CONFLICT")
    for change in ({}, {"scope": scope}, {"scope": "project", "context_mode": "legacy"}):
        error(client.post(CONVERSATIONS, json=body | change), 422, "VALIDATION_ERROR")
    assert database_state() == before
    for value in (scope, "project"):
        rows = client.get(CONVERSATIONS, params={"project_id": pid, "scope": value}).json()["items"]
        assert [row["id"] for row in rows] == ([old.id] if value == "project" else [])
    assert client.get(f"{CONVERSATIONS}/{old.id}?project_id={pid}").json()["conversation"]["scope"] == "project"
    assert client.patch(f"{CONVERSATIONS}/{old.id}?project_id={pid}", json={"title": "改名"}).json()["scope"] == "project"
    db_session.get(MutationRecord, (old.user_id, "conversation.create", "old-creation")).status = "invalidated"
    db_session.commit()
    error(client.post(CONVERSATIONS, json=body, headers=key), 409, "MUTATION_KEY_INVALID")
    legacy = client.post(CONVERSATIONS, json={"scope": scope}, headers={"X-Idempotency-Key": "legacy"})
    assert legacy.json()["scope"] == scope
    error(client.post(CONVERSATIONS, json={"scope": "study" if scope != "study" else "campus"},
                      headers={"X-Idempotency-Key": "legacy"}), 409, "MUTATION_KEY_CONFLICT")


def test_T02_T03_agent_project_binding(scene):
    client, db, _, pid, cid, _, _ = scene
    legacy = client.post(CONVERSATIONS, json={}).json()
    runs = API + "/agent/runs"
    body = {"conversation_id": legacy["id"], "message": "制定一份线性代数复习计划，每天60分钟"}
    headers = {"X-Idempotency-Key": "run-legacy"}
    correct = f"?project_id={legacy['project_id']}"
    wrong = f"?project_id={pid}"
    result = client.post(runs, json=body, headers=headers).json()
    assert client.post(runs + correct, json=body, headers=headers).json() == result
    error(client.post(runs + wrong, json=body, headers=headers), 404, "NOT_FOUND")
    error(client.post(runs + correct, json={"message": "计划"}), 422, "VALIDATION_ERROR")
    for query in ("?project_id=", correct + "&project_id=1"):
        error(client.post(runs + query, json=body), 422, "VALIDATION_ERROR")
    action = result["action"]
    path = f"{API}/agent/actions/{action['id']}"
    confirm = {"preview_hash": action["preview_hash"]}
    key = {"X-Idempotency-Key": "confirm-legacy"}
    error(client.post(path + "/cancel" + wrong), 404, "NOT_FOUND")
    assert client.get(API + "/agent/actions" + wrong).json()["items"] == []
    assert client.get(API + "/agent/actions" + correct).json()["items"][0]["id"] == action["id"]
    original = client.post(path + "/confirm", json=confirm, headers=key).json()
    assert client.post(path + "/confirm" + correct, json=confirm, headers=key).json() == original
    error(client.post(path + "/confirm" + wrong, json=confirm, headers=key), 404, "NOT_FOUND")
    error(client.post(runs + wrong, json=body | {"conversation_id": cid}), 409, "CONTEXT_MODE_UNSUPPORTED")


def test_R01_R03_R05_R07_S01_S04_S05_T03_session_replay(scene):
    client, db, model, pid, cid, url, body = scene
    model.answer = "同一条证据。[1] 重复引用。[1]"
    first = client.post(url, json=body)
    assert first.status_code == 200, first.text
    result = first.json()
    assert not result["replayed"]
    turn = db.get(ConversationTurn, result["turn"]["id"])
    assert "合成消息" not in turn.assembly_json and QUESTION not in turn.assembly_json
    assert db.get(MutationRecord, (turn.owner_id, "conversation.turn", body["client_request_id"])).result_json == (
        json.dumps({"turn_id": turn.id}))
    citation, = result["assistant"]["citations"]
    assert citation["citation_id"] == f"s-{turn.id}-1"
    path = f"{API}/sources/{citation['citation_id']}"
    query = f"?project_id={pid}"
    assert client.get(path + query).json()["quote"] == "合成消息"
    for wrong in (path, path + "?project_id=1", f"{API}/sources/s-{turn.id}-2" + query):
        error(client.get(wrong), 404, "NOT_FOUND")
    for wrong in ("01", "s-0-1", "s-1-01", "-1", "abc"):
        error(client.get(f"{API}/sources/{wrong}"), 422, "VALIDATION_ERROR")
    feedback = f"{API}/messages/{turn.assistant_message_id}/feedback"
    for wrong in ("", "?project_id=1"):
        error(client.post(feedback + wrong, json={"rating": "up"}), 404, "NOT_FOUND")
    for wrong in ("?project_id=", query + "&project_id=1"):
        error(client.post(feedback + wrong, json={"rating": "up"}), 422, "VALIDATION_ERROR")
    assert client.post(feedback + query, json={"rating": "up"}).status_code == 200
    assert client.get(API + "/admin/feedback").json()["total"] == 0
    assert replace(client, f"{PROJECTS}/{pid}", 1, body["sources"]).status_code == 200
    source = db.get(Conversation, citation["source_conversation_id"])
    source.last_message_at = source.last_message_at.replace(year=2030)
    db.add(Message(conversation_id=source.id, content="追加内容"))
    db.commit()
    before = database_state()
    replay = client.post(url, json=body | {"content": "  " + QUESTION + "\n", "expected_revision": 2,
                         "sources": [body["sources"][0] | {"mode": "default"}]}).json()
    assert replay["replayed"] and replay["turn"] == result["turn"] and replay["user"] == result["user"]
    assert replay["assistant"]["feedback"]["rating"] == "up"
    assert replay["assistant"]["citations"] == [citation]
    assert client.get(f"{CONVERSATIONS}/{cid}/messages" + query).json()["items"] == [
        replay["user"], replay["assistant"]]
    for changed in ({"content": QUESTION + " 新"}, {"sources": [body["sources"][0] | {"mode": "fixed"}]},
                    {"sources": [body["sources"][0] | {"version": "2030-01-01T00:00:00Z"}]}):
        error(client.post(url, json=body | changed), 409, "MUTATION_KEY_CONFLICT")
    error(client.post(url.replace(str(pid), "9999"), json=body), 409, "MUTATION_KEY_CONFLICT")
    assert database_state() == before and len(model.calls) == 1
    export = client.get(API + "/privacy/export").json()
    assert set(export) == set("exported_at profile plans tasks focus_sessions checkins personal_documents "
                              "conversations messages course_meetings grade_attempts academic_import_batches "
                              "track_targets personal_wiki_pages".split())
    for section, keys in _EXPORT_SECTION_KEYS.items():
        for row in [export[section]] if section == "profile" else export[section]:
            assert set(row) == keys
    assert all(c["scope"] == "project" for c in export["conversations"])
    assert client.delete(f"{CONVERSATIONS}/{cid}" + query).status_code == 200
    error(client.post(url, json=body), 404, "NOT_FOUND")
    assert db.get(ConversationTurn, turn.id, populate_existing=True) is not None


@pytest.mark.parametrize("mutation", ["delete", "content", "remove"])
def test_S02_S03_session_revocation(scene, mutation):
    client, db, model, pid, cid, url, body = scene
    first = client.post(url, json=body).json()
    citation = first["assistant"]["citations"][0]
    if mutation == "delete":
        assert client.delete(f"{CONVERSATIONS}/{citation['source_conversation_id']}?project_id={pid}").status_code == 200
    else:
        msg = db.get(Message, citation["source_message_id"])
        if mutation == "remove":
            db.delete(msg)
        else:
            msg.content = "改写"
        db.commit()
    before = database_state()
    result = client.post(url, json=body).json()
    assert result["context"] is None and result["assistant"]["masked"]
    assert result["assistant"]["content"] == "" and result["assistant"]["citations"] == []
    assert result["assistant"]["id"] == first["assistant"]["id"]
    assert client.get(f"{CONVERSATIONS}/{cid}/messages?project_id={pid}").json()["items"][-1] == result["assistant"]
    assert client.get(f"{API}/sources/{citation['citation_id']}?project_id={pid}").json() == {
        "kind": "session", "citation_id": citation["citation_id"], "citation_no": 1, "accessible": False,
        "masked": True, "reason": "SOURCE_UNAVAILABLE", "quote": ""}
    error(client.post(f"{API}/messages/{result['assistant']['id']}/feedback?project_id={pid}",
                      json={"rating": "up"}), 404, "NOT_FOUND")
    assert database_state() == before and len(model.calls) == 1


def test_R06_privacy_order(scene):
    client, db, model, pid, cid, url, body = scene
    assert client.post(url, json=body).status_code == 200
    assert client.post(url, json=body).json()["replayed"]
    generation = int(client.headers["X-Workspace-Generation"])
    result = client.post(API + "/privacy/delete-request", json={"scopes": ["conversations"], "confirm": True})
    assert result.status_code == 200, result.text
    db.expire_all()
    assert db.get(Conversation, cid).deleted_at
    assert db.scalar(select(ConversationTurn)) is None
    receipt = db.get(MutationRecord, (client.app.state.binding.owner_id, "conversation.turn", body["client_request_id"]))
    assert receipt.status == "invalidated"
    before = database_state()
    error(client.post(url, json=body), 409, "WORKSPACE_STALE")
    client.headers["X-Workspace-Generation"] = str(generation + 1)
    error(client.post(url, json=body), 409, "MUTATION_KEY_INVALID")
    error(client.post(url, json=body | {"content": "改写"}), 409, "MUTATION_KEY_CONFLICT")
    error(client.post(url, json=body | {"client_request_id": "fresh"}), 404, "NOT_FOUND")
    assert len(model.calls) == 1 and database_state() == before


def test_R02_R08_S01_S06_T11_mixed_sources(scene):
    client, db, model, pid, cid, url, body = scene
    version = document(db)
    unused = document(db, body="无关内容")
    body["sources"] += [intent(version), intent(unused)]
    model.answer = "申请需要课程表。[1] 校验消息。[2]"
    first = client.post(url, json=body)
    assert first.status_code == 200, first.text
    result = first.json()
    doc, session = result["assistant"]["citations"]
    assert doc["kind"] == "document" and type(doc["citation_id"]) is int
    assert session["kind"] == "session"
    assert len(db.scalars(select(MessageCitation)).all()) == 1
    path = f"{API}/sources/{doc['citation_id']}"
    query = f"?project_id={pid}"
    assert client.get(path + query).json()["quote"] == PASSAGE
    error(client.get(path), 404, "NOT_FOUND")
    error(client.get(path + "?project_id=1"), 404, "NOT_FOUND")
    assert db.scalar(select(CitationClickLog)) is None
    db.get(Conversation, cid).scope = "campus"
    db.commit()
    assert client.get(API + "/admin/messages").json()["total"] == 0
    assert client.get(API + "/admin/overview").json()["campus_conversations"] == 0
    error(client.post(API + "/admin/eval-candidates", json={"source_message_id": result["assistant"]["id"]}),
          404, "NOT_FOUND")
    unused.status = "withdrawn"
    db.commit()
    before = database_state()
    replay = client.post(url, json=body | {"sources": list(reversed(body["sources"]))}).json()
    assert replay["assistant"] == result["assistant"]
    assert len(replay["context"]["sources"]) == 2
    assert ("file", str(unused.document_id)) not in {(row["kind"], row["source_id"]) for row in replay["context"]["sources"]}
    assert database_state() == before
    version.status = "withdrawn"
    db.commit()
    before = database_state()
    masked = client.post(url, json=body).json()
    assert masked["assistant"]["masked"] and masked["context"] is None
    assert masked["turn"] == result["turn"]
    error(client.get(path + query), 404, "NOT_FOUND")
    hidden = client.get(f"{API}/sources/{session['citation_id']}" + query).json()
    assert set(hidden) == {"kind", "citation_id", "citation_no", "accessible", "masked", "reason", "quote"}
    assert hidden["masked"] and hidden["quote"] == ""
    assert len(model.calls) == 1 and database_state() == before


def test_T07_normalization_and_rejection(scene):
    client, db, model, pid, cid, url, body = scene
    before = database_state()
    for patch in ({"only_selected": True}, {"expected_revision": True}, {"client_request_id": " bad"},
                  {"content": " "}, {"content": " " * 2000 + "a"}, {"sources": body["sources"] * 2},
                  {"sources": body["sources"] * 101}, {"sources": [body["sources"][0] | {"preview": "伪造"}]},
                  {"sources": [body["sources"][0] | {"source_id": str(cid)}]},
                  {"sources": [body["sources"][0] | {"version": "bad"}]}):
        error(client.post(url, json=body | patch), 422, "VALIDATION_ERROR")
    for target in (url.split("?")[0], url + "&project_id=2", url.split("=")[0] + "="):
        error(client.post(target, json=body), 422, "VALIDATION_ERROR")
    for values in (["wrong"], ["turn-0001", "turn-0001"]):
        error(client.post(url, json=body, headers=[("X-Idempotency-Key", k) for k in values]),
              422, "VALIDATION_ERROR")
    error(client.post(url, json=body | {"sources": []}), 422, "CONTEXT_REQUIRED")
    error(client.post(url, json=body | {"expected_revision": 2}), 409, "REVISION_CONFLICT")
    assert not model.calls and database_state() == before


def test_T07_fingerprint_internal_whitespace_newline_and_unicode(scene):
    client, db, model, pid, cid, url, body = scene
    body["content"] = "合成 课程\n申请"
    assert client.post(url, json=body).status_code == 200
    before = database_state()
    for changed in ("合成  课程\n申请", "合成 课程\n 申请", "合成 课程\r\n申请"):
        error(client.post(url, json=body | {"content": changed}), 409, "MUTATION_KEY_CONFLICT")
    assert len(model.calls) == 1 and database_state() == before
    decomposed = body | {"client_request_id": "turn-0002", "content": "cafe\u0301 申请"}
    assert client.post(url, json=decomposed).status_code == 200
    before = database_state()
    error(client.post(url, json=decomposed | {"content": "caf\u00e9 申请"}), 409, "MUTATION_KEY_CONFLICT")
    assert len(model.calls) == 2 and database_state() == before


@pytest.mark.parametrize("answer", ["", None, "无引用", "伪造[2]", "错误[0]", "<REFUSE_NO_EVIDENCE>", "<CLARIFY>[1]", "<CANCEL>[1]"])
def test_T10_generation_error_zero_writes(scene, answer):
    client, db, model, pid, cid, url, body = scene
    before = database_state()
    model.answer = answer
    error(client.post(url, json=body), 502, "GENERATION_ERROR")
    assert database_state() == before


@pytest.mark.parametrize("point", ["finish", "flush", "commit", "timeout"])
def test_T10_faults(scene, monkeypatch, point):
    client, db, model, pid, cid, url, body = scene
    before = database_state()

    def fail(*args, **kwargs):
        raise TimeoutError("synthetic fault")

    if point == "timeout":
        model.hook = fail
        error(client.post(url, json=body), 502, "GENERATION_ERROR")
    else:
        if point == "finish":
            monkeypatch.setattr(idempotency, "finish", fail)
        elif point == "commit":
            monkeypatch.setattr(Session, "commit", fail)
        else:
            original = Session.flush

            def flush(self, *args, **kwargs):
                if any(isinstance(row, ConversationTurn) for row in self.new):
                    fail()
                return original(self, *args, **kwargs)
            monkeypatch.setattr(Session, "flush", flush)
        with pytest.raises(TimeoutError):
            client.post(url, json=body)
    assert database_state() == before


@pytest.mark.parametrize("same", [True, False])
def test_T09_concurrent_requests(scene, same):
    client, db, model, pid, cid, url, body = scene
    barrier = Barrier(2)
    model.hook = lambda: barrier.wait(timeout=8)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.post, url, json=body)
        second = pool.submit(client.post, url, json=body if same else body | {"client_request_id": "turn-0002"})
        results = [first.result(timeout=15), second.result(timeout=15)]
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    rows = db.scalars(select(ConversationTurn).order_by(ConversationTurn.id)).all()
    assert len(rows) == (1 if same else 2)
    if same:
        assert sorted(r.json()["replayed"] for r in results) == [False, True]
        assert results[0].json()["turn"] == results[1].json()["turn"]
    else:
        assert rows[0].assistant_message_id < rows[1].user_message_id
        assert rows[0].created_at < rows[1].created_at


@pytest.mark.parametrize("change,code", [("revision", "REVISION_CONFLICT"), ("message", "SOURCE_UNAVAILABLE"),
                                         ("append", "SOURCE_UNAVAILABLE"),
                                         ("target", "NOT_FOUND"), ("source", "NOT_FOUND")])
def test_T08_generation_race(scene, change, code):
    client, db, model, pid, cid, url, body = scene

    def change_source():
        with SessionLocal() as other:
            if change == "revision":
                other.get(Project, pid).revision += 1
            elif change == "message":
                other.scalar(select(Message)).content = "同一时间改写"
            elif change == "append":
                source = other.get(Conversation, int(body["sources"][0]["source_id"]))
                other.add(Message(conversation_id=source.id, role="user", content="并发追加"))
                source.last_message_at = source.last_message_at + timedelta(seconds=1)
            else:
                target = cid if change == "target" else int(body["sources"][0]["source_id"])
                session = other.get(Conversation, target)
                session.deleted_at = session.last_message_at
            other.commit()

    model.hook = change_source
    error(client.post(url, json=body), 404 if code == "NOT_FOUND" else 409, code)
    assert db.scalar(select(ConversationTurn)) is None
    assert db.scalar(select(MutationRecord).where(MutationRecord.action == "conversation.turn")) is None
    assert not db.scalars(select(Message).where(Message.conversation_id == cid)).all()


@pytest.mark.parametrize("condition", ["owner", "school", "disabled", "ocr", "expired", "invalid", "grade", "build"])
def test_T04_document_authorization(scene, condition):
    client, db, model, pid, cid, url, body = scene
    version = document(db)
    doc = db.get(Document, version.document_id)
    if condition == "owner":
        doc.scope = "personal"
        doc.owner_id = None
    elif condition == "school":
        doc.school_id = None
    elif condition == "disabled":
        db.get(School, 3442).is_active = False
    elif condition == "ocr":
        version.needs_ocr = True
    elif condition == "expired":
        version.expires_at = date(2000, 1, 1)
    elif condition == "invalid":
        version.departments_json = "{"
    elif condition == "grade":
        version.grades_json = '["其他年级"]'
    else:
        version.build_state = "failed"
    db.commit()
    before = database_state()
    response = client.post(url, json=body | {"sources": [intent(version)]})
    error(response, 409, "SOURCE_UNAVAILABLE") if condition == "build" else error(response, 404, "NOT_FOUND")
    assert not model.calls and database_state() == before


def test_T04_rebuild_changes_actual_evidence(scene):
    client, db, model, pid, cid, url, body = scene
    version = document(db)
    body["sources"] = [intent(version)]

    def rebuild():
        with SessionLocal() as other:
            other.scalar(select(DocumentChunk)).content = "同版本新内容"
            other.commit()

    model.hook = rebuild
    error(client.post(url, json=body), 409, "SOURCE_UNAVAILABLE")
    assert db.scalar(select(ConversationTurn)) is None


def test_T05_pack_version_dedup_and_member_loss(scene):
    client, db, model, pid, cid, url, body = scene
    batch = "b" * 32
    one, two = document(db, batch=batch), document(db, batch=batch, body="无关内容")
    digest = hashlib.sha256(f"{one.id},{two.id}".encode()).hexdigest()
    pack = {"kind": "pack", "source_id": batch, "version": digest}
    error(client.post(url, json=body | {"sources": [pack | {"version": "a" * 64}]}), 409, "SOURCE_UNAVAILABLE")
    body["sources"] = [pack, intent(one)]
    result = client.post(url, json=body).json()
    assert len(result["assistant"]["citations"]) == 1 and model.calls[0].count(PASSAGE) == 1
    snapshot = json.loads(db.get(ConversationTurn, result["turn"]["id"]).assembly_json)
    assert snapshot["sources"][1]["resolved_version_ids"] == [one.id, two.id]
    two.status = "withdrawn"
    db.commit()
    assert client.post(url, json=body).json()["assistant"]["masked"]
    error(client.post(url, json=body | {"client_request_id": "new-key"}), 404, "NOT_FOUND")
    assert len(model.calls) == 1


def test_T06_session_budget_and_no_recursion(scene):
    client, db, model, pid, cid, url, body = scene
    source = int(body["sources"][0]["source_id"])
    for i in range(12):
        db.add(Message(conversation_id=source, content=f"样本{i}"))
    db.add(Message(conversation_id=source, role="assistant", content="隐藏", reason_code="rag_pending"))
    db.commit()
    first = client.post(url, json=body).json()
    assert first["assistant"]["citations"][0]["kind"] == "session"
    assert "样本1\n" not in model.calls[0] and "隐藏" not in model.calls[0]
    assert model.calls[0].index("样本2") < model.calls[0].index("样本11")
    nested = {"kind": "session", "source_id": str(cid), "version": iso(db.get(Conversation, cid).last_message_at)}
    other = conversation(client, pid)
    assert client.post(f"{CONVERSATIONS}/{other}/turns?project_id={pid}", json=body | {
        "sources": [nested], "client_request_id": "nested"}).status_code == 200
    assert "请提交课程表" not in model.calls[-1]
    extra = session_source(db, conversation(client, pid), "A" * 600)
    for target in (int(extra["source_id"]), source):
        for _ in range(3):
            db.add(Message(conversation_id=target, content="B" * 700))
    db.commit()
    error(client.post(url, json=body | {"sources": [extra, *body["sources"]], "client_request_id": "large"}),
          422, "CONTEXT_TOO_LARGE")
    single = client.post(url, json=body | {"sources": [extra], "client_request_id": "short"}).json()
    assert model.calls[-1].count("B") == 1500
    assert single["assistant"]["citations"][0]["citation_no"] == 1


def test_R04_masked_assistant_dependency(scene):
    client, db, model, pid, cid, url, body = scene
    version = document(db)
    first = client.post(url, json=body | {"sources": [intent(version)]}).json()
    source = {"kind": "session", "source_id": str(cid), "version": iso(db.get(Conversation, cid).last_message_at)}
    other = conversation(client, pid)
    path = f"{CONVERSATIONS}/{other}/turns?project_id={pid}"
    payload = body | {"client_request_id": "new-key", "sources": [source]}
    assert client.post(path, json=payload).status_code == 200
    assert first["assistant"]["content"] in model.calls[-1]
    version.status = "withdrawn"
    db.commit()
    before = database_state()
    assert client.post(path, json=payload).json()["assistant"]["masked"]
    assert len(model.calls) == 2 and database_state() == before


def test_T10_config_and_replay_bypass(scene, monkeypatch):
    client, db, model, pid, cid, url, body = scene
    first = client.post(url, json=body).json()
    db.add(UserLlmSetting(user_id=client.app.state.binding.owner_id, mode="local_gateway"))
    db.commit()
    before = database_state()
    assert client.post(url, json=body).json()["turn"] == first["turn"]
    error(client.post(url, json=body | {"client_request_id": "local"}), 409, "LOCAL_GATEWAY_REQUIRES_DESKTOP")
    assert database_state() == before
    db.delete(db.scalar(select(UserLlmSetting)))
    db.commit()
    monkeypatch.setattr(service, "_generation_provider", lambda _: None)
    before = database_state()
    error(client.post(url, json=body | {"client_request_id": "invalid"}), 503, "LLM_CONFIG_INVALID")
    assert database_state() == before


def test_T12_immutable_and_corrupt_snapshot(scene):
    client, db, model, pid, cid, url, body = scene
    result = client.post(url, json=body).json()
    turn = db.get(ConversationTurn, result["turn"]["id"])
    turn.assembly_json = "{}"
    with pytest.raises(ValueError, match="immutable"):
        db.commit()
    db.rollback()
    db.delete(turn)
    with pytest.raises(ValueError, match="immutable"):
        db.commit()
    db.rollback()
    db.execute(text("UPDATE conversation_turn SET assembly_json='{}'"))
    db.commit()
    assert client.post(url, json=body).json()["assistant"]["masked"]
    assert len(model.calls) == 1


def test_T12_snapshot_citation_mapping_integrity(scene):
    from app.rag import retrieval
    client, db, model, pid, cid, url, body = scene
    version = document(db)
    body["sources"].append(intent(version))
    model.answer = "申请需要课程表。[1] 校验消息。[2]"
    first = client.post(url, json=body)
    assert first.status_code == 200, first.text
    result = first.json()
    turn = db.get(ConversationTurn, result["turn"]["id"])
    original = turn.assembly_json

    def tamper(change):
        snapshot = json.loads(original)
        change(snapshot)
        db.execute(text("UPDATE conversation_turn SET assembly_json=:j, assembly_hash=:h WHERE id=:i"),
                   {"j": assembly.canonical(snapshot), "h": retrieval.digest(snapshot), "i": turn.id})
        db.commit()

    def duplicate(snapshot):
        snapshot["citations"].append(dict(snapshot["citations"][0]))

    def wrong_kind(snapshot):
        first_mapping = snapshot["citations"][0]
        first_mapping["kind"] = "session" if first_mapping["kind"] == "document" else "document"

    def missing(snapshot):
        snapshot["citations"].pop()

    def out_of_range(snapshot):
        snapshot["citations"][0]["no"] = 9

    for change in (duplicate, wrong_kind, missing, out_of_range):
        tamper(change)
        before = database_state()
        replay = client.post(url, json=body)
        assert replay.status_code == 200, replay.text
        assert replay.json()["assistant"]["masked"] and replay.json()["context"] is None
        assert replay.json()["assistant"]["id"] == result["assistant"]["id"]
        assert database_state() == before
    assert len(model.calls) == 1


def test_V02_fixed_remains_usable_when_default_version_is_stale(scene):
    client, db, model, pid, cid, url, body = scene
    old = document(db)
    new = DocumentVersion(document_id=old.document_id, status="ready", version_no=2, build_state="succeeded",
                          chunk_count=1)
    db.add(new)
    db.flush()
    section = DocumentSection(version_id=new.id, section_index=0, content=PASSAGE, char_count=len(PASSAGE))
    db.add(section)
    db.flush()
    db.add(DocumentChunk(version_id=new.id, section_id=section.id, content=PASSAGE, chunk_index=0,
                         embedding_json=json.dumps(HashEmbeddingProvider().embed([PASSAGE])[0])))
    db.commit()
    assert client.post(f"{API}/admin/versions/{new.id}/publish", json={}).status_code == 200
    body["sources"] = [intent(old, mode="fixed")]
    result = client.post(url, json=body)
    assert result.status_code == 200, result.text
    citation, = result.json()["assistant"]["citations"]
    assert (citation["kind"], citation["version_no"]) == ("document", 1)
    before = database_state()
    error(client.post(url, json=body | {"client_request_id": "turn-0002", "sources": [intent(old)]}),
          409, "SOURCE_UNAVAILABLE")
    assert len(model.calls) == 1 and database_state() == before


def test_T07_no_implicit_mount_and_empty_session(scene):
    client, db, model, pid, cid, url, body = scene
    other = document(db)
    assert replace(client, f"{PROJECTS}/{pid}", 1, [intent(other)]).status_code == 200
    body["expected_revision"] = 2
    result = client.post(url, json=body)
    assert result.status_code == 200 and PASSAGE not in model.calls[0]
    assert result.json()["context"]["sources"] == [body["sources"][0] | {"used": True, "mode": "default"}]
    empty = conversation(client, pid)
    source = {"kind": "session", "source_id": str(empty), "version": iso(db.get(Conversation, empty).last_message_at)}
    error(client.post(url, json=body | {"client_request_id": "empty", "sources": [source]}), 422, "NO_EVIDENCE")
    assert len(model.calls) == 1


@pytest.mark.parametrize("phase", ["after_assembly", "before_commit"])
def test_T08_revalidate_before_model_and_commit(scene, monkeypatch, phase):
    client, db, model, pid, cid, url, body = scene
    version = document(db)
    body["sources"] = [intent(version)]

    def revoke():
        with SessionLocal() as other:
            other.get(DocumentVersion, version.id).status = "withdrawn"
            other.commit()

    if phase == "after_assembly":
        monkeypatch.setattr(service, "_generation_hook", revoke)
    else:
        original = turns._generate

        def generate(*args):
            result = original(*args)
            revoke()
            return result
        monkeypatch.setattr(turns, "_generate", generate)
    error(client.post(url, json=body), 404, "NOT_FOUND")
    assert len(model.calls) == (0 if phase == "after_assembly" else 1)
    assert db.scalar(select(ConversationTurn)) is None
    assert db.scalar(select(MutationRecord).where(MutationRecord.action == "conversation.turn")) is None
    assert db.scalar(select(Message).where(Message.conversation_id == cid)) is None


def test_T08_before_rerank_authorization(scene, monkeypatch):
    from app.rag import retrieval
    client, db, model, pid, cid, url, body = scene
    version = document(db)
    real = retrieval.retrieve

    def retrieve(*args, **kwargs):
        with SessionLocal() as other:
            other.get(DocumentVersion, version.id).status = "withdrawn"
            other.commit()
        return real(*args, **kwargs)

    monkeypatch.setattr(retrieval, "retrieve", retrieve)
    monkeypatch.setattr(retrieval, "get_reranker", lambda: pytest.fail("revoked content reached reranker"))
    error(client.post(url, json=body | {"sources": [intent(version)]}), 404, "NOT_FOUND")
    assert not model.calls


def test_R02_uncited_dependency_and_personal_privacy(scene):
    client, db, model, pid, cid, url, body = scene
    version = document(db, owner=client.app.state.binding.owner_id)
    body["sources"].append(intent(version))
    model.answer = "信息来自会话。[2]"
    result = client.post(url, json=body).json()
    assert result["assistant"]["citations"][0]["kind"] == "session"
    assert not db.scalars(select(MessageCitation)).all()
    assert client.delete(f"{API}/personal-documents/{version.document_id}").status_code == 200
    masked = client.post(url, json=body).json()
    assert masked["assistant"]["masked"] and masked["context"] is None
    assert client.post(API + "/privacy/delete-request", json={
        "scopes": ["personal_documents"], "confirm": True}).status_code == 200
    db.expire_all()
    assert db.get(ConversationTurn, result["turn"]["id"]) is not None
    assert client.get(f"{CONVERSATIONS}/{cid}/messages?project_id={pid}").json()["items"][-1]["masked"]
    assert len(model.calls) == 1


def test_R02_personal_cleanup_retains_snapshot(scene):
    client, db, model, pid, cid, url, body = scene
    version = document(db, owner=client.app.state.binding.owner_id)
    body["sources"] = [intent(version)]
    result = client.post(url, json=body).json()
    assert client.post(API + "/privacy/delete-request", json={
        "scopes": ["personal_documents"], "confirm": True}).status_code == 200
    db.expire_all()
    assert db.get(ConversationTurn, result["turn"]["id"]) is not None
    assert client.get(f"{CONVERSATIONS}/{cid}/messages?project_id={pid}").json()["items"][-1]["masked"]
    export = client.get(API + "/privacy/export").json()
    assert [m["content"] for m in export["messages"] if m["role"] == "assistant"] == [""]
    client.headers["X-Workspace-Generation"] = str(int(client.headers["X-Workspace-Generation"]) + 1)
    error(client.post(url, json=body), 409, "MUTATION_KEY_INVALID")


def test_T10_rate_limit_replay_and_receipt_integrity(scene, monkeypatch):
    from datetime import datetime
    client, db, model, pid, cid, url, body = scene
    monkeypatch.setattr(generation_limiter, "limit", 1)
    result = client.post(url, json=body).json()
    limited = client.post(url, json=body | {"client_request_id": "limited"})
    error(limited, 429, "RATE_LIMITED")
    assert int(limited.headers["Retry-After"]) > 0
    assert client.post(url, json=body).json()["turn"] == result["turn"]
    record = db.get(MutationRecord, (client.app.state.binding.owner_id, turns.ACTION, body["client_request_id"]))
    record.expires_at = datetime(2000, 1, 1)
    db.commit()
    error(client.post(url, json=body), 409, "MUTATION_KEY_EXPIRED")
    record.expires_at, record.result_json = None, ""
    db.commit()
    error(client.post(url, json=body), 409, "MUTATION_IN_PROGRESS")
    record.result_json = '{"turn_id": 99999}'
    db.commit()
    error(client.post(url, json=body), 409, "MUTATION_KEY_INVALID")
    assert len(model.calls) == 1


def test_T11_legacy_admin_exclusion_and_demo_reset(demo_client, db_session):
    from tests.conftest import owner_session
    client = demo_client
    owner = owner_session(client)
    pid = create(client)["id"]
    cid = conversation(client, pid)
    source = session_source(db_session, conversation(client, pid))
    url = f"{CONVERSATIONS}/{cid}/turns?project_id={pid}"
    result = client.post(url, json={"content": QUESTION, "client_request_id": "demo-turn",
                                   "expected_revision": 1, "sources": [source]})
    assert result.status_code == 200, result.text
    answer = result.json()["assistant"]
    db_session.get(Conversation, cid).scope = "campus"
    db_session.commit()
    feedback = client.post(f"{API}/messages/{answer['id']}/feedback?project_id={pid}", json={"rating": "down"})
    assert feedback.status_code == 200
    feedback_id = feedback.json()["feedback"]["id"]
    error(client.patch(f"{API}/admin/feedback/{feedback_id}", json={"status": "processing"}), 404, "NOT_FOUND")
    assert client.get(API + "/admin/overview").json()["pending_feedback"] == 0
    assert client.get(API + "/admin/rag-metrics").json()["summary"]["qa_total"] == 0
    assert client.get(API + "/admin/knowledge-gaps").json()["summary"]["gap_count"] == 0
    error(client.post(API + "/admin/eval-candidates", json={"source_feedback_id": feedback_id}), 404, "NOT_FOUND")
    reset = client.post(API + "/system/demo/reset", json={"confirm": True}, headers={
        "X-Idempotency-Key": "reset-turns", "X-Workspace-Generation": str(owner["generation"])})
    assert reset.status_code == 200, reset.text
    db_session.expire_all()
    assert db_session.scalar(select(ConversationTurn)) is None
    assert db_session.scalar(select(MutationRecord).where(MutationRecord.action == "conversation.turn")) is None
