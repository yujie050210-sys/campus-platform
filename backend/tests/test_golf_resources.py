"""HTTP and parser regressions for the local release's resource limits."""
import io
import json
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import UploadFile
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth.service import create_session
from app.core.config import settings
from app.core.errors import AppError
from app.core.redis_bus import MemoryBus
from app.core.resource_limits import generation_limiter, read_upload, upload_limiter
from app.db.models import Conversation, Document, DocumentChunk, DocumentVersion, User
from app.knowledge import service
from app.main import create_app
from app.rag import parsing
from tests.test_m2a_parsing import pdf


@pytest.fixture
def dist(tmp_path, monkeypatch):
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("app shell")
    (root / "assets" / "app.js").write_text("bundle")
    (root / "icon.txt").write_text("icon")
    (tmp_path / "outside.txt").write_text("outside")
    monkeypatch.setenv("FRONTEND_DIST", str(root))
    return root


def test_spa_restricts_resolved_files_and_reserved_routes(dist):
    with TestClient(create_app(startup_context={'port': 8000, 'testing': True, 'demo': False, 'allow_create': True}), base_url='http://127.0.0.1:8000') as client:
        assert client.get("/library/1").text == "app shell"
        assert client.get("/icon.txt").text == "icon"
        assert client.get("/assets/app.js").text == "bundle"
        for path in ("/api", "/api/missing", "/health", "/health/extra", "/ws/missing",
                     "/docs", "/redoc", "/openapi.json", "/api/docs", "/api/openapi.json",
                     "/%2e%2e/outside.txt", "/..%2foutside.txt", "/%252e%252e%252foutside.txt",
                     "/..%5coutside.txt", "/assets/..%2f..%2foutside.txt"):
            response = client.get(path)
            assert response.status_code == 404, path
            assert "outside" not in response.text


def test_atomic_quota_has_a_fixed_expiry_under_contention():
    bus = MemoryBus()

    def reserve(now):
        return bus.window_consume(("library", 1), limit=6, window_seconds=60, now=now)

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(reserve, [5.0] * 60))
    assert results.count(0) == 6
    assert results.count(60) == 54
    assert reserve(64.9) == 1
    assert reserve(65) == 0


@pytest.fixture
def accounts(db_session, monkeypatch, client):
    monkeypatch.setattr(settings, "redis_url", "")
    for limiter in (generation_limiter, upload_limiter):
        monkeypatch.setattr(limiter, "_bus", MemoryBus())
    from tests.conftest import owner_session
    body = owner_session(client)
    shared = {'Origin': 'http://127.0.0.1:8000', 'X-CSRF-Token': body['csrf_token'],
              'X-Workspace-Id': body['workspace_id'], 'X-Workspace-Generation': str(body['generation'])}
    headers = {'student': shared, 'admin': shared}
    conversation = Conversation(user_id=client.app.state.binding.owner_id, scope='personal')
    db_session.add(conversation)
    document = Document(title="合成资料", scope="campus", school_id=3442)
    db_session.add(document)
    db_session.commit()
    return headers, f"/api/v1/conversations/{conversation.id}", f"/api/v1/admin/documents/{document.id}/versions"


def test_generation_routes_share_quota_but_cancel_and_history_remain_available(accounts, client):
    headers, url, _ = accounts
    body = {"client_request_id": "quota-question", "content": "本月作业"}
    for index in range(20):
        result = client.post(url + "/messages", json=body, headers=headers["student"])
        assert result.status_code == 200
    for suffix in ("/messages", "/messages/stream", "/prepare-retrieval"):
        response = client.post(url + suffix, json=body, headers={**headers["student"], "X-Forwarded-For": "192.0.2.10"})
        assert response.status_code == 429 and 1 <= int(response.headers["Retry-After"]) <= 60
    assert client.post(url + "/messages/cancel", json={"request_id": "another-id"}, headers=headers["student"]).status_code == 200
    history = client.get(url + "/messages", headers=headers["student"]).json()["items"]
    assert [row["request_id"] for row in history if row["role"] == "assistant"] == ["quota-question", "another-id"]


def _upload(client, url, headers, content=b"synthetic document"):
    return client.post(url, files={"file": ("file.txt", content)}, data={"title": "合成资料"}, headers=headers)


def test_admin_upload_routes_share_six_attempts_and_personal_limit_is_independent(accounts, client, monkeypatch):
    headers, _, version_url = accounts
    monkeypatch.setattr(service, "ingest_document", lambda *args, **kwargs: {"ok": True})
    routes = ["/api/v1/admin/documents", version_url, "/api/v1/personal-documents"]
    for index in range(6):
        response = _upload(client, routes[index % len(routes)], headers["admin"])
        assert response.status_code == 200
    blocked = _upload(client, routes[2], {**headers["student"], "X-Forwarded-For": "192.0.2.11"})
    assert blocked.status_code == 429 and 1 <= int(blocked.headers["Retry-After"]) <= 60


def test_ingestion_slot_does_not_block_health_or_other_uploads(accounts, client, monkeypatch):
    headers, _, version_url = accounts
    entered, release = threading.Event(), threading.Event()

    def slow_ingest(*args, **kwargs):
        entered.set()
        assert release.wait(8)
        raise AppError("SYNTHETIC_FAILURE", "合成失败", 422)

    monkeypatch.setattr(service, "ingest_document", slow_ingest)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(_upload, client, "/api/v1/personal-documents", headers["student"])
        try:
            assert entered.wait(3)
            assert pool.submit(client.get, "/health/live").result(timeout=2).status_code == 200
            for url in ("/api/v1/admin/documents", version_url):
                busy = pool.submit(_upload, client, url, headers["admin"]).result(timeout=2)
                assert busy.status_code == 503 and busy.json()["code"] == "INGESTION_BUSY"
        finally:
            release.set()
        assert first.result(timeout=3).status_code == 422
    monkeypatch.setattr(service, "ingest_document", lambda *args, **kwargs: {"ok": True})
    assert _upload(client, version_url, headers["admin"]).status_code == 200


def test_upload_caps_actual_bytes_and_chunked_body(accounts, client, monkeypatch):
    headers, _, version_url = accounts
    monkeypatch.setattr(settings, "upload_max_mb", 1)
    oversized = b"a" * (settings.upload_max_bytes + 100)
    stream = io.BytesIO(oversized)
    with pytest.raises(AppError) as failure:
        read_upload(UploadFile(stream))
    assert failure.value.status_code == 413 and stream.tell() == settings.upload_max_bytes + 1
    for role, url in (("student", "/api/v1/personal-documents"), ("admin", "/api/v1/admin/documents"), ("admin", version_url)):
        assert _upload(client, url, headers[role], oversized).status_code == 413
        chunked = client.post(url, content=iter([oversized, oversized]), headers=headers[role])
        assert chunked.status_code == 413


def test_parse_timeout_reaps_child_and_allows_next_document(tmp_path, monkeypatch):
    path = tmp_path / "short.txt"
    path.write_text("recovery")
    started = []
    popen = parsing.subprocess.Popen

    def record_child(*args, **kwargs):
        child = popen(*args, **kwargs)
        started.append(child)
        return child

    with monkeypatch.context() as patch:
        patch.setattr(parsing.subprocess, "Popen", record_child)
        patch.setattr(parsing, "PARSE_TIMEOUT_SECONDS", 0.001)
        with pytest.raises(AppError) as error:
            parsing.parse_document(path, "txt")
        assert error.value.code == "DOCUMENT_PARSE_TIMEOUT"
        assert len(started) == 1 and started[0].returncode is not None
    assert parsing.parse_document(path, "txt").segments[0].text == "recovery"


def test_pdf_page_limit_and_missing_tail_are_rejected(tmp_path):
    path = pdf(tmp_path / "long.pdf", [([], False)] * 501)
    with pytest.raises(AppError) as too_long:
        parsing.parse_document(path, "pdf")
    assert too_long.value.code == "PDF_PAGE_LIMIT_EXCEEDED"
    path.write_bytes(path.read_bytes()[:-10])
    with pytest.raises(AppError) as incomplete:
        parsing.parse_document(path, "pdf")
    assert incomplete.value.code == "DOCUMENT_INCOMPLETE"


@pytest.mark.parametrize("sizes", [(11,), (6, 5)])
def test_docx_budget_checks_single_and_cumulative_parts(tmp_path, monkeypatch, sizes):
    path = tmp_path / "parts.docx"
    monkeypatch.setattr(parsing, "DOCX_MAX_EXPANDED_BYTES", 10)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for index, size in enumerate(sizes):
            archive.writestr(f"part{index}", b"a" * size)
    with pytest.raises(AppError) as error:
        parsing._guard_docx_expansion(path)
    assert error.value.code == "DOCX_ZIP_BUDGET_EXCEEDED"


def test_publish_rechecks_pdf_coverage_even_after_ready(accounts, db_session, client, tmp_path):
    headers, _, version_url = accounts
    path = pdf(tmp_path / "two.pdf", [([(50, 250, f"A complete page of course notes {n}.")], False) for n in (1, 2)])
    response = client.post(version_url, files={"file": ("two.pdf", path.read_bytes())}, headers=headers["admin"])
    assert response.status_code == 200, response.text
    version = db_session.get(DocumentVersion, response.json()["version"]["id"])
    rows = db_session.scalars(select(DocumentChunk).where(DocumentChunk.version_id == version.id)).all()
    assert len(rows) == 2
    locator = rows[1].locator_json
    rows[1].locator_json = json.dumps({"page": 1})
    db_session.commit()
    rejected = client.post(f"/api/v1/admin/versions/{version.id}/publish", json={}, headers=headers["admin"])
    assert rejected.status_code == 409 and rejected.json()["code"] == "DOCUMENT_INCOMPLETE"
    db_session.refresh(version)
    assert version.status == "ready"
    rows[1].locator_json = locator
    db_session.commit()
    original = service.storage.resolve(version.file_path)
    original.write_bytes(path.read_bytes()[:-10])
    publish_url = f"/api/v1/admin/versions/{version.id}/publish"
    rejected = client.post(publish_url, json={}, headers=headers["admin"])
    assert rejected.status_code == 409 and rejected.json()["code"] == "DOCUMENT_INCOMPLETE"
    original.write_bytes(path.read_bytes())
    assert client.post(publish_url, json={}, headers=headers["admin"]).status_code == 200


@pytest.mark.parametrize("problem", ["truncated", "missing", "partial_ocr"])
def test_incomplete_parser_result_fails_build_and_cannot_publish(
    accounts, db_session, client, tmp_path, monkeypatch, problem,
):
    headers, _, version_url = accounts
    path = pdf(tmp_path / "incomplete.pdf", [([(50, 250, "visible course notes")], False)] * 2)
    parsed = parsing.ParsedDocument(segments=[parsing.Segment("visible course notes", "p1", {"page": 1}, 1)],
                                    page_count=2, needs_ocr=problem == "partial_ocr",
                                    truncated=problem == "truncated")
    monkeypatch.setattr(service, "parse_document", lambda *_: parsed)
    response = client.post(version_url, files={"file": ("incomplete.pdf", path.read_bytes())}, headers=headers["admin"])
    assert response.status_code == 422
    assert response.json()["code"] == ("OCR_REQUIRED" if problem == "partial_ocr" else "DOCUMENT_INCOMPLETE")
    version = db_session.scalar(select(DocumentVersion).where(DocumentVersion.file_name == "incomplete.pdf"))
    assert version.status == "failed" and version.chunk_count == 0
    rejected = client.post(f"/api/v1/admin/versions/{version.id}/publish", json={}, headers=headers["admin"])
    assert rejected.status_code == 409
