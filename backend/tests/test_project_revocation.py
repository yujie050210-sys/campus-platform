"""O-003 transactions and mode-sensitive project mounts."""
from datetime import date
from hashlib import sha256

import pytest
from sqlalchemy import select

from app.auth.service import actor_from
from app.db.models import (AuditLog, Conversation, DocumentVersion, Project, ProjectSource, User, UserSession)
from app.projects.revocation import inspect_mounts
from tests.test_projects import CONVERSATIONS, PROJECTS, create, intent, replace
from tests.test_turns import API, conversation, database_state, document, session_source


def _pack(batch, *versions):
    digest = sha256(",".join(str(v.id) for v in sorted(versions, key=lambda v: v.id)).encode()).hexdigest()
    return {"kind": "pack", "source_id": batch, "version": digest}


def _saved(db, pid):
    db.expire_all()
    return db.get(Project, pid).revision, db.scalars(select(ProjectSource).where(ProjectSource.project_id == pid)).all()


def test_C01_C05_withdraw_pack_and_file_once(client, owner_headers, db_session):
    db = db_session
    batch = "1" * 32
    one, two = document(db, batch=batch), document(db, batch=batch)
    first, second, untouched = [create(client, name)["id"] for name in ("项目甲", "项目乙", "项目丙")]
    for pid in (first, second):
        sources = [intent(one, mode="fixed"), _pack(batch, one, two), intent(two)]
        assert replace(client, f"{PROJECTS}/{pid}", 1, sources).status_code == 200
    response = client.post(f"{API}/admin/versions/{one.id}/withdraw", json={"reason": "合成撤回"})
    assert response.status_code == 200, response.text
    for pid in (first, second):
        revision, rows = _saved(db, pid)
        assert revision == 3 and [row.version for row in rows] == [str(two.id)]
    assert _saved(db, untouched) == (1, [])
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "version.withdrawn")).all()) == 1


def test_C02_C05_V01_V02_V03_publish_refresh_replace(client, owner_headers, db_session):
    db = db_session
    old = document(db)
    pid, fixed = create(client)["id"], create(client, "固定")["id"]
    path = f"{PROJECTS}/{pid}"
    key = {"X-Idempotency-Key": "mount-default"}
    assert replace(client, path, 1, [intent(old)], headers=key).status_code == 200
    assert replace(client, f"{PROJECTS}/{fixed}", 1, [intent(old, mode="fixed")]).status_code == 200
    new = DocumentVersion(document_id=old.document_id, status="ready", version_no=2, build_state="succeeded",
                          chunk_count=1)
    db.add(new)
    db.commit()
    assert client.post(f"{API}/admin/versions/{new.id}/publish", json={}).status_code == 200
    assert client.get(path + "/sources").json() == {"project_id": pid, "revision": 2, "items": []}
    assert _saved(db, pid)[0] == 2 and len(_saved(db, pid)[1]) == 1
    for headers in (key, {}):
        response = replace(client, path, 1, [intent(old)], headers=headers)
        assert response.status_code == 409 and response.json()["code"] == "SOURCE_UNAVAILABLE"
    assert client.get(f"{PROJECTS}/{fixed}/sources").json()["items"][0]["version"] == str(old.id)
    option, = client.get(path + "/context-options?kinds=file").json()["items"]
    assert option["version"] == str(new.id)
    assert replace(client, path, 2, [intent(new)]).status_code == 200
    third = DocumentVersion(document_id=old.document_id, status="ready", version_no=3, build_state="succeeded",
                            chunk_count=1)
    db.add(third)
    db.commit()
    response = client.post(f"{API}/admin/versions/{third.id}/publish", json={"replaces_version_ids": [old.id]})
    assert response.status_code == 200 and response.json()["replaced_ids"] == [old.id]
    assert _saved(db, fixed) == (3, [])
    assert _saved(db, pid)[0] == 3
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "version.published")).all()) == 2


@pytest.mark.parametrize("method", ["personal", "conversation", "combined", "personal_documents", "conversations"])
def test_C03_C04_C06_cleanup(client, owner_headers, db_session, method):
    db = db_session
    pid = create(client)["id"]
    cid = conversation(client, pid)
    version = document(db, owner=client.app.state.binding.owner_id)
    sources = [intent(version), session_source(db, cid)]
    assert replace(client, f"{PROJECTS}/{pid}", 1, sources).status_code == 200
    if method == "personal":
        response = client.delete(f"{API}/personal-documents/{version.document_id}")
    elif method == "conversation":
        response = client.delete(f"{CONVERSATIONS}/{cid}?project_id={pid}")
    else:
        scopes = ["personal_documents", "conversations"] if method == "combined" else [method]
        response = client.post(API + "/privacy/delete-request", json={"confirm": True, "scopes": scopes})
    assert response.status_code == 200, response.text
    revision, rows = _saved(db, pid)
    assert revision == 3
    assert [row.kind for row in rows] == ([] if method == "combined" else [
        "session" if method.startswith("personal") else "file"])


def test_C04_cleanup_rollback(client, owner_headers, db_session, monkeypatch):
    from app.privacy import routes
    pid = create(client)["id"]
    cid = conversation(client, pid)
    assert replace(client, f"{PROJECTS}/{pid}", 1, [session_source(db_session, cid)]).status_code == 200
    before = database_state()

    def fail(*args):
        raise RuntimeError("synthetic rollback")

    monkeypatch.setattr(routes, "_invalidate_mutations", fail)
    with pytest.raises(RuntimeError, match="rollback"):
        client.post(API + "/privacy/delete-request", json={"scopes": ["conversations"], "confirm": True})
    assert database_state() == before


def test_C07_verify_and_repair(client, owner_headers, db_session):
    db = db_session
    pid = create(client)["id"]
    old, valid, temporary = document(db), document(db), document(db)
    assert replace(client, f"{PROJECTS}/{pid}", 1, [intent(v) for v in (old, valid, temporary)]).status_code == 200
    old.status = "withdrawn"
    temporary.expires_at = date(2000, 1, 1)
    db.commit()
    actor = actor_from(db.get(User, client.app.state.binding.owner_id), db.scalar(select(UserSession)))
    before = database_state()
    preview = inspect_mounts(db, actor)
    assert [row["status"] for row in preview] == ["remove", "review"]
    assert database_state() == before
    assert inspect_mounts(db, actor, repair=True) == preview
    revision, rows = _saved(db, pid)
    assert revision == 3 and [row.version for row in rows] == [str(valid.id), str(temporary.id)]
    assert inspect_mounts(db, actor) == preview[1:]
    inspect_mounts(db, actor, repair=True)
    assert _saved(db, pid)[0] == 3
