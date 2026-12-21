"""M3-D V3/V7/V8/V9: synthetic-only DB, providers and ARQ queue doubles."""
import asyncio
import json
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from tests.owner_support import Actor
from app.auth.service import require_actor, hash_password
from app.core.config import settings
from app.db.models import (Document, DocumentChunk, DocumentVersion, PersonalWikiPage,
                           User, UserLlmSetting, WikiCompileTask)
from app.wiki import service as wiki
from app.wiki import compiler_worker as worker

API = "/api/v1"
PASSWORD = "m3d-synthetic-password"


@pytest.fixture
def signed(client, db_session, monkeypatch):
    from app.main import app
    from app.core.redis_bus import get_bus
    # Physical ids can repeat after each isolated test database is recreated.
    from app.knowledge import service as knowledge
    knowledge._PDF_PAGE_CACHE.clear()
    user = User(username="m3d_student", password_hash=hash_password(PASSWORD), role="student",
                display_name="synthetic", department="synthetic", grade="2026", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(user)
    db_session.commit()
    actor = Actor(user.id, user.role, 0, user.status, user.username, user.display_name,
                  user.department, user.grade, user.school_id)
    app.dependency_overrides[require_actor] = lambda: actor
    monkeypatch.setattr(settings, "redis_url", "")
    get_bus().reset()
    yield client, db_session, actor
    app.dependency_overrides.clear()
    get_bus().reset()


def source(db, user_id, *, scope="personal", text="## Synthetic topic\nOnly synthetic evidence."):
    doc = Document(owner_id=user_id if scope == "personal" else None, scope=scope,
                   title="Synthetic source", category="synthetic", status="active", school_id=3442)
    db.add(doc)
    db.flush()
    version = DocumentVersion(document_id=doc.id, version_no=1, status="ready" if scope == "personal" else "published",
                              file_hash="a" * 64, file_type="txt", parser_version="v1", file_path="")
    db.add(version)
    db.flush()
    if text:
        db.add(DocumentChunk(version_id=version.id, chunk_index=0, content=text, locator_json='{"page":1}'))
    db.commit()
    return doc, version


def compile_doc(client, doc_id, **extra):
    return client.post(API + "/personal-wiki/compile", json={"document_ids": [doc_id], **extra})


def compiled_page(client, db, actor):
    doc, version = source(db, actor.user_id)
    response = compile_doc(client, doc.id)
    assert response.status_code == 200, response.text
    task = response.json()["task"]
    assert task["status"] == "succeeded", task
    page_id = task["result_summary"]["published_pages"][0]
    return doc, version, client.get(f"{API}/personal-wiki/{page_id}").json()


def test_mock_compilation_zero_network_and_idempotency(signed, monkeypatch):
    client, db, actor = signed
    monkeypatch.setattr(wiki, "provider_for_task", lambda *a, **k: pytest.fail("Mock must never resolve BYOK"))
    doc, _ = source(db, actor.user_id)
    headers = {"X-Idempotency-Key": "synthetic-compile"}
    body = {"document_ids": [doc.id]}
    first = client.post(API + "/personal-wiki/compile", json=body, headers=headers)
    second = client.post(API + "/personal-wiki/compile", json=body, headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json()["task"]["id"] == second.json()["task"]["id"]
    assert second.json()["task"]["llm_calls_used"] == 0
    assert len(list(db.scalars(select(PersonalWikiPage)))) == 1


def test_d8_recompile_preserves_manual_body_patch_invalidates_and_accepts(signed):
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    assert page["status"] == "fresh" and not page["has_user_edits"]
    direct = compile_doc(client, doc.id, wiki_id=page["id"])
    assert direct.json()["task"]["result_summary"]["published_pages"] == [page["id"]]
    page = client.get(f"{API}/personal-wiki/{page['id']}").json()
    url = f"{API}/personal-wiki/{page['id']}"
    edited = client.patch(url, json={"expected_version": page["version"], "body_md": "My synthetic notes"}).json()
    result = compile_doc(client, doc.id, wiki_id=page["id"]).json()["task"]
    assert result["result_summary"]["pending_candidates"] == [page["id"]]
    candidate = client.get(url).json()
    assert candidate["body_md"] == "My synthetic notes" and candidate["status"] == "stale"
    patched = client.patch(url, json={"expected_version": candidate["version"], "body_md": "Later notes"}).json()
    assert not patched["has_pending_candidate"]
    compile_doc(client, doc.id, wiki_id=page["id"])
    candidate = client.get(url).json()
    accepted = client.post(url + "/resolve-candidate", json={"expected_version": candidate["version"],
                                                            "decision": "accept_candidate", "append_mine": True})
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "edited" and accepted.json()["has_user_edits"]
    assert "Later notes" in accepted.json()["body_md"]
    compile_doc(client, doc.id, wiki_id=page["id"])
    candidate = client.get(url).json()
    accepted = client.post(url + "/resolve-candidate", json={"expected_version": candidate["version"],
                                                            "decision": "accept_candidate"})
    assert accepted.json()["status"] == "fresh" and not accepted.json()["has_user_edits"]


@pytest.mark.parametrize("change", ["version", "parser"])
def test_candidate_rejects_rebound_or_reparsed_source(signed, change):
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    url = f"{API}/personal-wiki/{page['id']}"
    client.patch(url, json={"expected_version": page["version"], "body_md": "Mine"})
    compile_doc(client, doc.id, wiki_id=page["id"])
    page = client.get(url).json()
    if change == "parser":
        db.execute(update(DocumentVersion).where(DocumentVersion.id == version.id).values(parser_version="v2"))
    else:
        db.add(DocumentVersion(document_id=doc.id, version_no=2, status="ready", file_hash="b" * 64, parser_version="v1"))
    db.commit()
    response = client.post(url + "/resolve-candidate", json={"expected_version": page["version"], "decision": "accept_candidate"})
    assert response.status_code == 409 and response.json()["code"] == "SOURCE_STALE"
    assert client.get(url).json()["body_md"] == "Mine"


@pytest.mark.parametrize("role", ["admin", "school_admin"])
def test_owner_capabilities_do_not_depend_on_legacy_role(signed, role):
    client, db, actor = signed
    from app.main import app
    from dataclasses import replace
    app.dependency_overrides[require_actor] = lambda: replace(actor, role=role)
    assert client.get(API + '/personal-wiki').status_code == 200
    created = client.post(API + '/personal-wiki', json={'slug': 'owner-page', 'title': 'Owner page'})
    assert created.status_code == 200, created.text
    assert client.get(API + '/personal-wiki/' + str(created.json()['id'])).status_code == 200
    assert client.get(API + '/personal-wiki/999999').status_code == 404
    assert client.get(API + '/personal-wiki/compile-tasks/999999').status_code == 404
    assert client.get(API + '/library').status_code == 200


def test_cross_owner_and_campus_compile_are_uniform_404(signed):
    client, db, actor = signed
    other = User(username="m3d_other", password_hash="synthetic", role="student", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(other)
    db.commit()
    foreign, _ = source(db, other.id)
    campus, _ = source(db, actor.user_id, scope="campus")
    for doc_id in (foreign.id, campus.id, 999999):
        assert compile_doc(client, doc_id).status_code == 404


def test_local_gateway_never_falls_back_and_empty_source_is_terminal(signed):
    client, db, actor = signed
    doc, _ = source(db, actor.user_id, text="")
    response = compile_doc(client, doc.id)
    assert response.json()["task"]["status"] == "dead_letter" and response.json()["task"]["error_code"] == "EMPTY_SOURCE"
    db.add(UserLlmSetting(user_id=actor.user_id, mode="local_gateway"))
    db.commit()
    response = compile_doc(client, doc.id)
    assert response.status_code == 422 and response.json()["code"] == "LOCAL_GATEWAY_COMPILE_UNSUPPORTED"


class Queue:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    async def enqueue_job(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.fail:
            raise OSError("synthetic queue failure")


def queued_task(db, actor, doc, *, provider="mock"):
    task = wiki.new_compile_task(db, actor.user_id, {"document_ids": [doc.id]}, wiki.uuid7())
    task.provider_mode = provider
    db.commit()
    return task.id


@pytest.mark.parametrize("kind", ["initial", "retry", "expired", "exhausted"])
def test_dual_condition_reaper_recovers_orphans_without_spending_budget(signed, kind):
    client, db, actor = signed
    doc, _ = source(db, actor.user_id)
    ident = queued_task(db, actor, doc)
    row = db.get(WikiCompileTask, ident)
    row.updated_at = wiki.now() - timedelta(seconds=61)
    if kind == "retry":
        row.attempt, row.next_retry_at = 1, wiki.now() - timedelta(seconds=1)
    if kind in ("expired", "exhausted"):
        row.status, row.lease_token = "running", "old-lease"
        row.lease_expires_at = wiki.now() - timedelta(seconds=1)
        row.attempt = 3 if kind == "exhausted" else 1
    db.commit()
    queue = Queue()
    result = asyncio.run(worker.reap_expired_wiki_compile_tasks({"redis": queue}))
    db.expire_all()
    row = db.get(WikiCompileTask, ident)
    if kind == "exhausted":
        assert row.status == "dead_letter" and result["dead_letter"] == 1 and not queue.calls
    else:
        assert row.status == "queued" and len(queue.calls) == 1
        assert row.llm_calls_used == 0 and row.attempt == (0 if kind == "initial" else 1)
        assert row.lease_token is None
        asyncio.run(worker.compile_personal_wiki({"redis": queue}, ident))
        db.expire_all()
        assert db.get(WikiCompileTask, ident).status == "succeeded"


def test_retry_budget_including_schema_repair_is_at_most_three(signed, monkeypatch):
    client, db, actor = signed
    doc, _ = source(db, actor.user_id)
    ident = queued_task(db, actor, doc, provider="byok")
    calls = []

    class Provider:
        def generate(self, *args):
            calls.append(1)
            return '{"pages":[]}'

    monkeypatch.setattr(wiki, "provider_for_task", lambda *a, **k: Provider())
    queue = Queue()
    for _ in range(4):
        db.execute(update(WikiCompileTask).where(WikiCompileTask.id == ident).values(next_retry_at=wiki.now()))
        db.commit()
        asyncio.run(worker.compile_personal_wiki({"redis": queue}, ident))
    db.expire_all()
    row = db.get(WikiCompileTask, ident)
    assert row.status == "dead_letter" and len(calls) == row.llm_calls_used == 3
    assert row.attempt <= 3
    assert not list(db.scalars(select(PersonalWikiPage)))


@pytest.mark.parametrize("bad", ['<script>alert(1)</script>', '![x](https://external.invalid/x)', 'javascript:alert(1)'])
def test_invalid_html_images_or_executable_markdown_cannot_publish(bad):
    snap = [dict(document_id=1, version_id=1, file_hash="a" * 64, parser_version="v1")]
    raw = {"pages": [dict(slug="topic", title="Topic", category="test", body_md=bad,
                           backlinks_json="[]", source_document_ids=[1])]}
    with pytest.raises(wiki.AppError, match="Wiki") as error:
        wiki.validate_output(raw, snap)
    assert error.value.code == "SCHEMA_INVALID"


def test_timeout_clears_lease_and_late_provider_cannot_publish(signed, monkeypatch):
    import threading
    client, db, actor = signed
    doc, _ = source(db, actor.user_id)
    ident = queued_task(db, actor, doc, provider="byok")
    gate, finished = threading.Event(), threading.Event()

    class Provider:
        def generate(self, *args):
            gate.wait(timeout=2)
            finished.set()
            return '{"pages":[]}'

    monkeypatch.setattr(wiki, "provider_for_task", lambda *a, **k: Provider())
    monkeypatch.setattr(worker, "PROVIDER_TIMEOUT", .02)

    async def scenario():
        try:
            result = await worker.compile_personal_wiki({"redis": Queue()}, ident)
            assert result["error_code"] == "PROVIDER_TIMEOUT"
            db.expire_all()
            row = db.get(WikiCompileTask, ident)
            assert row.status == "queued" and row.lease_token is None and row.llm_calls_used == 1
        finally:
            gate.set()
    asyncio.run(scenario())
    assert finished.wait(timeout=2)
    assert not list(db.scalars(select(PersonalWikiPage)))


def test_failed_queue_submission_is_reaped_again_after_aging(signed):
    client, db, actor = signed
    doc, _ = source(db, actor.user_id)
    ident = queued_task(db, actor, doc)
    for failure in (True, False):
        db.execute(update(WikiCompileTask).where(WikiCompileTask.id == ident).values(updated_at=wiki.now() - timedelta(seconds=61)))
        db.commit()
        queue = Queue(fail=failure)
        asyncio.run(worker.reap_expired_wiki_compile_tasks({"redis": queue}))
        assert len(queue.calls) == 1
    asyncio.run(worker.compile_personal_wiki({}, ident))
    db.expire_all()
    assert db.get(WikiCompileTask, ident).status == "succeeded"


@pytest.mark.parametrize("code", ["UPSTREAM_RETRYABLE", "LLM_CONFIG_INVALID"])
def test_upstream_retryable_budget_and_permanent_4xx_zero_retry(signed, monkeypatch, code):
    client, db, actor = signed
    doc, _ = source(db, actor.user_id)
    ident = queued_task(db, actor, doc, provider="byok")
    calls, queue = [], Queue()

    class Provider:
        def generate(self, *args):
            calls.append(1)
            wiki.fail(code, 503)

    monkeypatch.setattr(wiki, "provider_for_task", lambda *a, **k: Provider())
    for _ in range(4):
        db.execute(update(WikiCompileTask).where(WikiCompileTask.id == ident).values(next_retry_at=wiki.now()))
        db.commit()
        asyncio.run(worker.compile_personal_wiki({"redis": queue}, ident))
    db.expire_all()
    row = db.get(WikiCompileTask, ident)
    assert row.status == "dead_letter"
    assert len(calls) == row.llm_calls_used == (1 if code == "LLM_CONFIG_INVALID" else 3)
    assert len(queue.calls) == (0 if code == "LLM_CONFIG_INVALID" else 2)


def test_publish_exception_rolls_back_entire_page_batch(signed, monkeypatch):
    client, db, actor = signed
    doc, _ = source(db, actor.user_id)
    ident = queued_task(db, actor, doc)
    original = wiki.bind_sources

    def broken(*args):
        original(*args)
        raise RuntimeError("synthetic publish failure")

    monkeypatch.setattr(wiki, "bind_sources", broken)
    asyncio.run(worker.compile_personal_wiki({"redis": Queue()}, ident))
    assert not list(db.scalars(select(PersonalWikiPage)))
    from app.db.models import PersonalWikiSource
    assert not list(db.scalars(select(PersonalWikiSource)))


def test_cross_source_output_rejected_and_no_deleted_target_resurrection(signed, monkeypatch):
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    snap = wiki.source_snapshot(db, actor.user_id, [doc.id])
    with pytest.raises(wiki.AppError) as error:
        wiki.validate_output({"pages": [dict(slug="x", title="X", category="C", body_md="body", backlinks_json="[]",
                                              source_document_ids=[999999])]}, snap)
    assert error.value.code == "SCHEMA_INVALID"
    ident = queued_task(db, actor, doc)
    assert client.delete(f"{API}/personal-wiki/{page['id']}").status_code == 200
    asyncio.run(worker.compile_personal_wiki({}, ident))
    db.expire_all()
    row = db.get(PersonalWikiPage, page["id"])
    assert row.deleted_at is not None and row.body_md == ""
    assert db.get(WikiCompileTask, ident).status == "canceled"


def test_byok_ssrf_and_redirects_use_existing_guard_without_credentials_in_errors(signed, monkeypatch):
    client, db, actor = signed
    doc, _ = source(db, actor.user_id)
    db.add(UserLlmSetting(user_id=actor.user_id, mode="byok", base_url="https://127.0.0.1/v1",
                          model_name="synthetic", api_key_ciphertext="cipher", api_key_nonce="nonce"))
    db.commit()
    ident = queued_task(db, actor, doc, provider="byok")
    task = db.get(WikiCompileTask, ident)
    provider = wiki.provider_for_task(db, task)
    with pytest.raises(wiki.AppError) as error:
        provider.generate(wiki.SYSTEM_PROMPT, "synthetic input")
    assert error.value.code == "LLM_CONFIG_INVALID"
    assert all(x not in error.value.message for x in ("cipher", "nonce", "127.0.0.1", "Authorization"))
    from app.core.ssrf import RejectRedirects
    assert RejectRedirects().redirect_request(None, None, 302, "", {}, "https://example.invalid") is None


def test_no_redis_sync_has_one_attempt_on_failure(signed, monkeypatch):
    client, db, actor = signed
    doc, _ = source(db, actor.user_id)
    ident = queued_task(db, actor, doc, provider="byok")

    class Provider:
        def generate(self, *a):
            wiki.fail("UPSTREAM_RETRYABLE", 503)

    monkeypatch.setattr(wiki, "provider_for_task", lambda *a, **k: Provider())
    asyncio.run(worker.compile_personal_wiki({}, ident, synchronous=True))
    db.expire_all()
    row = db.get(WikiCompileTask, ident)
    assert (row.attempt, row.llm_calls_used, row.status) == (1, 1, "dead_letter")


def test_cookie_write_auth_still_requires_origin_and_csrf(signed):
    client, db, actor = signed
    from app.main import app
    app.dependency_overrides.pop(require_actor)
    login = __import__('tests.owner_support', fromlist=['launch_response']).launch_response(client, "m3d_student")
    assert login.status_code == 200
    response = client.post(API + "/personal-wiki", headers={"Origin": "http://127.0.0.1:8000"},
                           json={"slug": "csrf-required", "title": "Synthetic"})
    assert response.status_code == 403 and response.json()["code"] == "CSRF_INVALID"
    response = client.post(API + "/personal-wiki", headers={"Origin": "https://external.invalid"},
                           json={"slug": "origin-required", "title": "Synthetic"})
    assert response.status_code == 403 and response.json()["code"] == "ORIGIN_REJECTED"


def test_manual_crud_cas_keep_mine_and_unavailable_candidate_erasure(signed):
    client, db, actor = signed
    manual = client.post(API + "/personal-wiki", json={"slug": "manual", "title": "Manual", "body_md": "Mine"})
    assert manual.status_code == 200 and manual.json()["has_user_edits"] is True
    assert manual.json()["status"] == "edited"
    url = f"{API}/personal-wiki/{manual.json()['id']}"
    assert client.patch(url, json={"expected_version": 99, "body_md": "lost"}).status_code == 409
    doc, version = source(db, actor.user_id)
    assert compile_doc(client, doc.id, wiki_id=manual.json()["id"]).json()["task"]["status"] == "succeeded"
    candidate = client.get(url).json()
    kept = client.post(url + "/resolve-candidate", json={"expected_version": candidate["version"], "decision": "keep_mine"})
    assert kept.status_code == 200 and kept.json()["body_md"] == "Mine"
    assert not kept.json()["has_pending_candidate"]
    compile_doc(client, doc.id, wiki_id=manual.json()["id"])
    candidate = client.get(url).json()
    db.execute(update(DocumentVersion).where(DocumentVersion.id == version.id).values(status="withdrawn"))
    db.commit()
    response = client.post(url + "/resolve-candidate", json={"expected_version": candidate["version"], "decision": "accept_candidate"})
    assert response.status_code == 409 and response.json()["code"] == "SOURCE_UNAVAILABLE"
    current = client.get(url).json()
    assert current["body_md"] == "Mine" and not current["has_pending_candidate"]
    assert client.delete(url, params={"expected_version": current["version"]}).status_code == 200
    assert client.get(url).status_code == 404


def test_other_student_cannot_read_or_mutate_wiki_task_plan_or_pdf(signed):
    from dataclasses import replace
    from app.main import app
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    task = db.scalar(select(WikiCompileTask).where(WikiCompileTask.owner_id == actor.user_id))
    other = User(username="m3d_idor_student", password_hash="synthetic", role="student", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(other)
    db.commit()
    app.dependency_overrides[require_actor] = lambda: replace(actor, user_id=other.id)
    requests = [("get", f"/personal-wiki/{page['id']}", None),
                ("patch", f"/personal-wiki/{page['id']}", {"expected_version": page["version"], "body_md": "foreign"}),
                ("delete", f"/personal-wiki/{page['id']}", None),
                ("get", f"/personal-wiki/compile-tasks/{task.id}", None),
                ("post", "/personal-wiki/compile", {"document_ids": [doc.id]}),
                ("post", f"/personal-wiki/{page['id']}/resolve-candidate", {"expected_version": page["version"], "decision": "keep_mine"}),
                ("post", f"/personal-wiki/{page['id']}/plan-preview", {
                    "exam_date": (wiki.clock.local_date() + timedelta(days=10)).isoformat(), "daily_minutes": 30}),
                ("get", f"/library/{doc.id}/file", None), ("head", f"/library/{doc.id}/file", None)]
    for method, path, body in requests:
        response = client.request(method, API + path, **({"json": body} if body is not None else {}))
        assert response.status_code == 404, (method, path, response.text)
    assert client.get(API + "/personal-wiki").json()["items"] == []


def test_new_wiki_endpoints_require_login(client):
    assert client.get(API + "/personal-wiki").status_code == 401
    assert client.get(API + "/personal-wiki/compile-tasks/1").status_code == 401
    assert client.get(API + "/library/1/file").status_code == 401


def test_personal_ingestion_ready_takes_user_lock_before_task_version_locks(signed, monkeypatch):
    from sqlalchemy import event
    from app.core import db_locks
    from app.core.storage import storage
    from app.db.models import IngestionTask
    from app.knowledge import service as knowledge
    client, db, actor = signed
    doc, version = source(db, actor.user_id)
    version.file_path = storage.put_bytes(b"Synthetic final ingestion lock regression.", suffix=".txt")
    version.status = "processing"
    task = IngestionTask(version_id=version.id, status="running", stage="index", attempt=1,
                         lease_token="synthetic-ingestion-lease")
    db.add(task)
    db.commit()
    version_id, task_id = version.id, task.id
    db.rollback()
    events = []
    original_lock = db_locks.lock_sync_domain

    def user_lock(session, user_id):
        events.append(("user", user_id))
        return original_lock(session, user_id)

    def row_lock(state):
        if state.is_select and getattr(state.statement, "_for_update_arg", None) is not None:
            tables = {getattr(table, "name", "") for table in state.statement.get_final_froms()}
            if tables & {"ingestion_task", "document_version"}:
                events.append(("row", sorted(tables)))

    monkeypatch.setattr(db_locks, "lock_sync_domain", user_lock)
    event.listen(db, "do_orm_execute", row_lock)
    try:
        assert knowledge._build(version_id, task_id, db, lease="synthetic-ingestion-lease", worker=True)
    finally:
        event.remove(db, "do_orm_execute", row_lock)
    assert events and events[0] == ("user", actor.user_id), events
    assert any(kind == "row" for kind, _ in events), events
    db.expire_all()
    assert db.get(DocumentVersion, version_id).status == "ready"


@pytest.mark.parametrize("new_version", [False, True])
def test_ingestion_ready_marks_existing_older_or_reparsed_wiki_binding_stale(signed, new_version):
    from app.core.storage import storage
    from app.db.models import IngestionTask
    from app.knowledge import service as knowledge
    client, db, actor = signed
    doc, original, page = compiled_page(client, db, actor)
    version = (DocumentVersion(document_id=doc.id, version_no=2, status="processing", file_type="txt",
                               parser_version="v1", file_hash="b" * 64) if new_version else original)
    version.status = "processing"
    version.file_path = storage.put_bytes(b"Synthetic newly ready version.", suffix=".txt")
    db.add(version)
    db.flush()
    task = IngestionTask(version_id=version.id, status="running", stage="index", attempt=1,
                         lease_token="synthetic-provenance-lease")
    db.add(task)
    db.commit()
    assert knowledge._build(version.id, task.id, db, lease="synthetic-provenance-lease", worker=True)
    current = client.get(f"{API}/personal-wiki/{page['id']}").json()
    assert current["status"] == "stale" and current["body_md"] == page["body_md"]
    assert current["version"] > page["version"] and current["sync_seq"] > page["sync_seq"]
