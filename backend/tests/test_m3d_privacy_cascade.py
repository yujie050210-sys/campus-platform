"""V11: DB-first deletion, complete tombstone/task erasure, rotating file cleanup."""
import asyncio
import json
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.core.storage import storage
from app.db.models import (AuditLog, DocumentVersion, PersonalWikiPage, PersonalWikiSource, WikiCompileTask)
from app.knowledge import service as knowledge
from app.wiki import service as wiki
from backend.tests.test_m3d_wiki_compile import API, PASSWORD, signed, compiled_page, source, queued_task


def audits(db, action):
    return list(db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))


def purge(client):
    return client.post(API + "/privacy/delete-request", json={"confirm": True,
                                                             "scopes": ["personal_documents"]})


def test_document_delete_erases_unedited_wiki_and_inline_file_ack(signed):
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    version = db.get(DocumentVersion, version.id, populate_existing=True)
    version.file_path = storage.put_bytes(b"synthetic", suffix=".txt")
    db.commit()
    path = storage.resolve(version.file_path)
    assert client.delete(f"{API}/personal-documents/{doc.id}").status_code == 200
    db.expire_all()
    row = db.get(PersonalWikiPage, page["id"])
    assert row.delete_reason == "doc_delete" and row.slug == f"deleted-{row.id}"
    assert (row.title, row.category, row.body_md, row.source_snapshot_hash, row.backlinks_json) == ("", "", "", "", "[]")
    assert not row.has_user_edits and row.compiled_candidate_md is None
    assert not path.exists() and db.get(DocumentVersion, version.id).file_path == ""
    ack = audits(db, "storage.cleanup_succeeded")
    assert len(ack) == 1 and json.loads(ack[0].detail_json) == {"outcome": "deleted", "via": "inline"}
    assert client.delete(f"{API}/personal-documents/{doc.id}").status_code == 404


def test_source_delete_keeps_user_notes_stale_and_cancels_active_compile(signed):
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    url = f"{API}/personal-wiki/{page['id']}"
    client.patch(url, json={"expected_version": page["version"], "body_md": "User-owned notes"})
    ident = queued_task(db, actor, doc)
    assert client.delete(f"{API}/personal-documents/{doc.id}").status_code == 200
    db.expire_all()
    row = db.get(PersonalWikiPage, page["id"])
    assert row.body_md == "User-owned notes" and row.status == "stale" and row.deleted_at is None
    task = db.get(WikiCompileTask, ident)
    assert task.status == "canceled" and task.lease_token is None
    assert not list(db.scalars(select(PersonalWikiSource)))


def test_multi_source_delete_preserves_unedited_body_and_remaining_source(signed):
    client, db, actor = signed
    first, _ = source(db, actor.user_id, text="Synthetic first source")
    second, _ = source(db, actor.user_id, text="Synthetic second source")
    response = client.post(API + "/personal-wiki/compile", json={"document_ids": [first.id, second.id]})
    page_id = response.json()["task"]["result_summary"]["published_pages"][0]
    before = client.get(f"{API}/personal-wiki/{page_id}").json()
    assert client.delete(f"{API}/personal-documents/{first.id}").status_code == 200
    after = client.get(f"{API}/personal-wiki/{page_id}").json()
    assert after["status"] == "stale" and after["body_md"] == before["body_md"]
    assert after["deleted_at"] is None and after["has_user_edits"] is False
    assert after["source_document_ids"] == [second.id]
    assert after["version"] > before["version"] and after["sync_seq"] > before["sync_seq"]


def test_privacy_purge_task_full_erasure_and_export_exact_eleven_keys(signed):
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    export = client.get(API + "/privacy/export").json()["personal_wiki_pages"]
    assert len(export) == 1
    assert set(export[0]) == {"id", "client_uuid", "slug", "title", "category", "body_md", "status",
                              "source_document_ids", "version", "created_at", "updated_at"}
    assert export[0]["source_document_ids"] == [doc.id]
    result = purge(client)
    assert result.status_code == 200 and result.json()["removed"] == {"personal_documents": 1}
    db.expire_all()
    row = db.get(PersonalWikiPage, page["id"])
    assert row.delete_reason == "privacy_purge" and row.slug == f"purged-{row.id}" and row.category == ""
    for task in db.scalars(select(WikiCompileTask)):
        assert (task.status, task.source_snapshot_json, task.input_snapshot_hash, task.options_json,
                task.model_name, task.result_summary_json) == ("canceled", "[]", "", "{}", "", "{}")
        assert task.error_code is task.error_summary is task.lease_token is task.lease_expires_at is task.next_retry_at is None
    assert client.get(API + "/privacy/export").json()["personal_wiki_pages"] == []


def test_db_failure_does_not_unlink_any_file(signed, monkeypatch):
    client, db, actor = signed
    doc, version = source(db, actor.user_id)
    version.file_path = storage.put_bytes(b"synthetic rollback", suffix=".txt")
    db.commit()
    path = storage.resolve(version.file_path)
    calls = []
    monkeypatch.setattr(storage, "delete", lambda key: calls.append(key) or "deleted")
    from app.privacy import routes
    monkeypatch.setattr(routes, "_invalidate_mutations", lambda *a: (_ for _ in ()).throw(RuntimeError("synthetic failure")))
    with pytest.raises(RuntimeError, match="synthetic failure"):
        routes.delete_request(routes.DeleteInput(confirm=True, scopes=["personal_documents"]), actor, db)
    assert calls == [] and path.exists()
    db.expire_all()
    assert db.get(DocumentVersion, version.id).status == "ready"


def test_failed_inline_delete_updates_same_privacy_audit_and_cron_confirms(signed, monkeypatch):
    client, db, actor = signed
    doc, version = source(db, actor.user_id)
    version.file_path = storage.put_bytes(b"synthetic", suffix=".txt")
    db.commit()
    real = storage.delete
    monkeypatch.setattr(storage, "delete", lambda key: "failed")
    result = purge(client)
    assert result.status_code == 200 and result.json()["failed_files"] == 1
    rows = audits(db, "privacy.delete")
    assert len(rows) == 1 and json.loads(rows[0].detail_json)["failed_files"] == 1
    db.expire_all()
    assert db.get(DocumentVersion, version.id).file_path
    monkeypatch.setattr(storage, "delete", real)
    asyncio.run(knowledge.reap_deleted_document_files({}))
    db.expire_all()
    assert db.get(DocumentVersion, version.id).file_path == ""
    assert json.loads(audits(db, "storage.cleanup_succeeded")[0].detail_json) == {"outcome": "deleted", "via": "cron"}
    assert len(audits(db, "privacy.delete")) == 1


def test_missing_inline_file_is_explicit_ack_not_failed(signed, monkeypatch):
    client, db, actor = signed
    doc, version = source(db, actor.user_id)
    version.file_path = "aa/synthetic-missing.txt"
    db.commit()
    response = purge(client)
    assert response.json()["failed_files"] == 0
    assert json.loads(audits(db, "storage.cleanup_succeeded")[0].detail_json) == {"outcome": "missing", "via": "inline"}


def test_cron_rotates_failed_first_hundred_to_allow_101st(signed, monkeypatch):
    client, db, actor = signed
    doc, _ = source(db, actor.user_id)
    for n in range(2, 103):
        db.add(DocumentVersion(document_id=doc.id, version_no=n, status="deleted", file_path=f"synthetic-{n}",
                               updated_at=wiki.now() - timedelta(days=1)))
    db.commit()
    monkeypatch.setattr(storage, "delete", lambda key: "missing" if key == "synthetic-102" else "failed")
    assert asyncio.run(knowledge.reap_deleted_document_files({}))["failed"] == 100
    assert asyncio.run(knowledge.reap_deleted_document_files({}))["scanned"] >= 1
    db.expire_all()
    last = db.scalar(select(DocumentVersion).where(DocumentVersion.document_id == doc.id, DocumentVersion.version_no == 102))
    assert last.file_path == ""
    assert any(row.target_id == last.id for row in audits(db, "storage.cleanup_succeeded"))
