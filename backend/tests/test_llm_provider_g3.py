"""B16 contracts using synthetic evidence and real loopback HTTP transport."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Event, Lock, Thread
import time

import pytest
from sqlalchemy import func, select, update

from tests.owner_support import Actor
from app.auth.service import hash_password
from app.conversations import service
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.db.models import Conversation, Document, DocumentChunk, DocumentVersion, Message, User
from app.rag import answering
from app.rag.embedding import provider as embedding


API = "/api/v1"
QUESTION = "学籍登记截止日前需要完成登记。"
PASSWORD = "b16-synthetic-password"


@contextmanager
def _http_stub():
    state = {"requests": [], "status": 200, "answer": "需要完成登记。[1]", "delay": 0.0,
             "entered": Event(), "release": Event(), "blocking": False, "raw": None}
    lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *arguments):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with lock:
                state["requests"].append({"path": self.path, "authorization": self.headers.get("Authorization"),
                                          "content_type": self.headers.get("Content-Type"),
                                          "accept": self.headers.get("Accept"),
                                          "user_agent": self.headers.get("User-Agent"), "body": payload})
                status, answer, delay, raw = state["status"], state["answer"], state["delay"], state["raw"]
            state["entered"].set()
            if state["blocking"]:
                state["release"].wait(10)
            time.sleep(delay)
            body = raw if raw is not None else json.dumps({"choices": [{"message": {"content": answer}}]}).encode()
            self.send_response(status)
            if 300 <= status < 400:
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/redirect-target")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def do_GET(self):
            with lock:
                state["requests"].append({"path": self.path, "authorization": self.headers.get("Authorization")})
            self.send_response(200)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        state["release"].set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


def _configure(monkeypatch, base_url, provider="local", key=""):
    monkeypatch.setattr(settings, "model_provider", provider)
    monkeypatch.setattr(settings, "llm_base_url", base_url)
    monkeypatch.setattr(settings, "llm_api_key", key)
    monkeypatch.setattr(settings, "llm_model", "synthetic-model")
    monkeypatch.setattr(settings, "llm_timeout_seconds", 5.0)


def _evidence():
    return [{"text": QUESTION, "title": "合成登记资料", "version_no": 1,
             "publisher": "合成测试", "is_demo": False}]


def _account(db):
    user = User(username="b16-synthetic-student", password_hash=hash_password(PASSWORD), role="student",
                display_name="合成账号", department="合成院系", grade="2026级", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(user)
    db.commit()
    return Actor(user_id=user.id, role=user.role, session_id=0, status=user.status,
                 username=user.username, display_name=user.display_name, department=user.department, grade=user.grade)


def _source(db, actor):
    document = Document(title="合成登记资料", scope="personal", owner_id=actor.user_id, status="active")
    db.add(document)
    db.flush()
    version = DocumentVersion(document_id=document.id, version_no=1, status="ready", file_name="synthetic.md",
                              publisher="合成测试", build_state="ready", chunk_count=1)
    db.add(version)
    db.flush()
    db.add(DocumentChunk(version_id=version.id, chunk_index=0, content=QUESTION,
                         locator_json='{"heading_path":"登记"}', embedding_json=json.dumps(embedding.embed([QUESTION])[0])))
    db.commit()
    return version.id


def _login(client, actor):
    from tests.owner_support import login_headers
    return login_headers(client, actor)


def _send_api(client, headers, request_id):
    response = client.post(f"{API}/conversations", json={"scope": "personal"}, headers=headers)
    assert response.status_code == 200
    conversation_id = response.json()["id"]
    response = client.post(f"{API}/conversations/{conversation_id}/messages",
                           json={"content": QUESTION, "client_request_id": request_id}, headers=headers)
    assert response.status_code == 200
    return conversation_id, response.json()


def _assert_error(error, status, code, message):
    assert error.status_code == status
    assert error.code == code
    assert error.message == message
    assert error.detail == {}


def test_g01_default_mock_unchanged_and_config_two_keys(client):
    assert settings.model_provider == "mock"
    assert type(settings).model_fields["model_provider"].default == "mock"
    assert client.get(f"{API}/auth/config").status_code == 404
    from tests.conftest import owner_session
    owner_session(client)
    assert client.get(f"{API}/system/bootstrap").json()['generation_model'] == {'provider': 'mock', 'model': 'mock-extractive-v1'}
    result = answering.build_answer(QUESTION, _evidence(), "personal")
    assert result["status"] == "answered"
    assert "根据你上传的学习资料《合成登记资料》" in result["answer"]
    assert f"- {QUESTION} [1]" in result["answer"]
    assert result["citation_ids"] == [1]
    assert callable(getattr(answering, "get_llm", None))
    assert answering.get_llm().model == "mock-extractive-v1"


def test_g02_relay_bearer_key_and_cited_answer(client, db_session, monkeypatch):
    actor = _account(db_session)
    _source(db_session, actor)
    headers = _login(client, actor)
    conversations = []
    with _http_stub() as (state, base_url):
        for name in ("relay", "openai"):
            _configure(monkeypatch, base_url, name, "synthetic-test-key")
            conversation_id, result = _send_api(client, headers, f"b16-g02-{name}")
            conversations.append(conversation_id)
            assert result["assistant"]["answer_status"] == "answered"
            assert result["replayed"] is False
            assert result["assistant"]["citations"][0]["citation_no"] == 1
            assert result["assistant"]["content"] == "需要完成登记。[1]"
        assert len(set(conversations)) == 2
        assert len(state["requests"]) == 2
        for request in state["requests"]:
            assert request["path"] == "/v1/chat/completions"
            assert request["authorization"] == "Bearer synthetic-test-key"
            assert request["content_type"] == request["accept"] == "application/json"
            assert request["user_agent"]
            assert request["body"]["model"] == "synthetic-model"
            assert request["body"]["temperature"] == 0
            assert [message["role"] for message in request["body"]["messages"]] == ["system", "user"]
            assert QUESTION in request["body"]["messages"][1]["content"]
            assert "[1]" in request["body"]["messages"][1]["content"]


def test_g03_local_no_key_direct_connect(client, db_session, monkeypatch):
    actor = _account(db_session)
    _source(db_session, actor)
    headers = _login(client, actor)
    conversations = []
    with _http_stub() as (state, base_url):
        for name in ("local", "ollama", "lmstudio"):
            _configure(monkeypatch, base_url, name)
            conversation_id, result = _send_api(client, headers, f"b16-g03-{name}")
            conversations.append(conversation_id)
            assert result["assistant"]["answer_status"] == "answered"
            assert result["assistant"]["citations"][0]["citation_no"] == 1
            assert result["replayed"] is False
        assert len(set(conversations)) == 3
        assert len(state["requests"]) == 3
        assert all(request["authorization"] is None for request in state["requests"])


def test_g04_config_invalid_503_no_request(monkeypatch):
    with _http_stub() as (state, base_url):
        cases = [("openai", base_url, "", 5), ("relay", base_url, "  ", 5),
                 ("ollama", "http://remote.invalid/v1", "", 5),
                 ("local", "http://remote.invalid/v1", "synthetic-test-key", 5),
                 ("local", "http://[::ffff:8.8.8.8]/v1", "synthetic-test-key", 5),
                 ("local", "http://localhost./v1", "", 5),
                 ("local", "http://[::broken/v1", "", 5), ("local", "https:///v1", "", 5),
                 ("local", base_url, "", 0), ("unknown", base_url, "", 5)]
        for name, url, key, timeout in cases:
            _configure(monkeypatch, url, name, key)
            monkeypatch.setattr(settings, "llm_timeout_seconds", timeout)
            with pytest.raises(AppError) as caught:
                answering.build_answer(QUESTION, _evidence(), "personal")
            _assert_error(caught.value, 503, "LLM_CONFIG_INVALID", "模型服务配置无效")
        assert state["requests"] == []


def test_g05_citation_missing_when_no_bracket(monkeypatch):
    with _http_stub() as (state, base_url):
        _configure(monkeypatch, base_url)
        state["answer"] = "没有引用编号的合成回答"
        result = answering.validate_citations(answering.build_answer(QUESTION, _evidence(), "personal"), _evidence())
        assert result["status"] == "error"
        assert result["reason_code"] == "CITATION_MISSING"
        assert result["answer"] == ""
        state["answer"] = "NO_EVIDENCE 即使有编号也必须拒答 [1]"
        result = answering.build_answer(QUESTION, _evidence(), "personal")
        assert result == {"status": "refused", "answer": "", "citation_ids": [], "reason_code": "NO_EVIDENCE"}
        for raw in (b"not-json", b'{"choices":[]}', b'{"choices":[{"message":{"content":null}}]}'):
            state["raw"] = raw
            with pytest.raises(AppError) as caught:
                answering.build_answer(QUESTION, _evidence(), "personal")
            _assert_error(caught.value, 502, "GENERATION_ERROR", "模型服务暂时不可用")


def test_g06_citation_invalid_when_out_of_range(monkeypatch):
    evidence = _evidence() + [{**_evidence()[0], "title": "第二份合成资料"}]
    with _http_stub() as (state, base_url):
        _configure(monkeypatch, base_url)
        state["answer"] = "越界编号 [9]"
        result = answering.validate_citations(answering.build_answer(QUESTION, evidence, "personal"), evidence)
        assert result["status"] == "error"
        assert result["reason_code"] == "CITATION_INVALID"
        assert result["answer"] == ""
        assert result["citation_ids"] == []
        state["answer"] = "第二条 [2] 第一条 [1] 再引第二条 [2]"
        result = answering.build_answer(QUESTION, evidence, "personal")
        assert result["status"] == "answered"
        assert result["citation_ids"] == [2, 1]
        state["answer"] = "[1]" + "字" * 1196 + "[2]后续内容"
        result = answering.build_answer(QUESTION, evidence, "personal")
        assert len(result["answer"]) <= 1200
        assert result["answer"] == "[1]" + "字" * 1196
        assert result["citation_ids"] == [1]


def test_g07_no_evidence_refused_without_request(monkeypatch):
    with _http_stub() as (state, base_url):
        _configure(monkeypatch, base_url, "relay")
        for evidence in ([], [{"text": " \t\n"}]):
            assert answering.build_answer(QUESTION, evidence, "personal") == {
                "status": "refused", "answer": "", "citation_ids": [], "reason_code": "NO_EVIDENCE"}
        assert state["requests"] == []


def test_g08_upstream_5xx_and_timeout_502_no_secret_leak(monkeypatch):
    with _http_stub() as (state, base_url):
        _configure(monkeypatch, base_url, "relay", "synthetic-test-key")
        for status, delay, expected_status, expected_code, message in (
            (500, 0, 502, "GENERATION_ERROR", "模型服务暂时不可用"),
            (200, 0.5, 502, "GENERATION_ERROR", "模型服务暂时不可用"),
            (302, 0, 502, "GENERATION_ERROR", "模型服务暂时不可用"),
            (401, 0, 503, "LLM_CONFIG_INVALID", "模型服务配置无效"),
            (403, 0, 503, "LLM_CONFIG_INVALID", "模型服务配置无效"),
        ):
            state.update(status=status, delay=delay, answer="upstream-secret-body synthetic-test-key")
            monkeypatch.setattr(settings, "llm_timeout_seconds", 0.2 if delay else 5.0)
            with pytest.raises(AppError) as caught:
                answering.build_answer(QUESTION, _evidence(), "personal")
            _assert_error(caught.value, expected_status, expected_code, message)
            assert "synthetic-test-key" not in str(caught.value)
            assert "upstream-secret-body" not in str(caught.value)
            assert base_url not in str(caught.value)
        assert len(state["requests"]) == 5
        assert all(request["path"] == "/v1/chat/completions" for request in state["requests"])
        print("g08: 5xx / timeout / 3xx / 401 / 403; stub_requests=5; redirect_followups=0; secrets_not_disclosed")


def test_g09_cancel_during_slow_generation_user_cancelled(db_session, monkeypatch):
    actor = _account(db_session)
    _source(db_session, actor)
    conversation = Conversation(user_id=actor.user_id, scope="personal", title="新会话")
    db_session.add(conversation)
    db_session.commit()
    conversation_id = conversation.id
    request_id = "b16-g09-cancel"
    with _http_stub() as (state, base_url):
        _configure(monkeypatch, base_url, "local")
        monkeypatch.setattr(settings, "llm_timeout_seconds", 15.0)
        state["blocking"] = True

        def generate():
            with SessionLocal() as independent:
                return service.send_message(actor, independent, conversation_id, QUESTION, request_id)

        def cancel():
            with SessionLocal() as independent:
                return service.cancel_message(actor, independent, conversation_id, request_id)

        pool = ThreadPoolExecutor(max_workers=2)
        try:
            generated = pool.submit(generate)
            assert state["entered"].wait(5)
            assert not generated.done()
            cancelled = pool.submit(cancel).result(timeout=5)
            assert not generated.done()
            state["release"].set()
            result = generated.result(timeout=10)
        finally:
            state["release"].set()
            pool.shutdown(wait=True)
            service.set_generation_hook(None)
        assert cancelled["replayed"] is False
        assert result["replayed"] is True
        assert result["assistant"]["id"] == cancelled["assistant"]["id"]
        assert result["assistant"]["answer_status"] == "cancelled"
        assert result["assistant"]["reason_code"] == "USER_CANCELLED"
        assert result["assistant"]["content"] == ""
        assert result["assistant"]["citations"] == []
        assert len(state["requests"]) == 1
        with SessionLocal() as independent:
            assert independent.scalar(select(func.count()).select_from(Message).where(
                Message.conversation_id == conversation_id, Message.request_id == request_id,
                Message.role == "assistant")) == 1


def test_g10_source_withdrawn_during_generation_and_provider_snapshot(client, db_session, monkeypatch):
    actor = _account(db_session)
    version_id = _source(db_session, actor)
    headers = _login(client, actor)

    def withdraw():
        with SessionLocal() as independent:
            independent.execute(update(DocumentVersion).where(DocumentVersion.id == version_id).values(status="withdrawn"))
            independent.commit()

    with _http_stub() as (state, base_url):
        _configure(monkeypatch, base_url, "local")
        service.set_generation_hook(withdraw)
        try:
            conversation_id, result = _send_api(client, headers, "b16-g10-withdraw")
        finally:
            state["release"].set()
            service.set_generation_hook(None)
        assistant = result["assistant"]
        assert assistant["answer_status"] == "refused"
        assert assistant["reason_code"] == "SOURCE_UNAVAILABLE"
        assert assistant["content"] == ""
        assert assistant["citations"] == []
        assert len(state["requests"]) == 1
        with SessionLocal() as independent:
            stored = independent.get(Message, assistant["id"])
            assert stored.conversation_id == conversation_id
            snapshot = json.loads(stored.config_snapshot_json)
            assert snapshot["provider"] == "local" and snapshot["scope"] == "personal"
            assert snapshot["top_k"] == settings.rag_top_k
            assert snapshot["candidate_k"] == settings.rag_candidate_k
            assert snapshot["chunking"]["child_target"] == 320 and snapshot["prompt_version"]
            assert "chunk_target" not in snapshot and "base_url" not in snapshot
            assert "llm_api_key" not in stored.config_snapshot_json
