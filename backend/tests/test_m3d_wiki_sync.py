"""V10/V15: strict CAS, metadata-only snapshots, tombstones and real writer lock."""
import json
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.core.db_locks import enter_user_write_tx, acquire_user_write_lock_in_tx
from app.db.models import PersonalWikiPage, SyncOpLog, UserPreference
from app.wiki import service as wiki
from backend.tests.test_m3d_wiki_compile import API, PASSWORD, signed


def op(entity_id, action="upsert", payload=None, version=None):
    result = dict(entity="personal_wiki_page", client_uuid=entity_id, op_id=str(uuid4()), action=action,
                  payload=payload or {})
    if version is not None:
        result["base_version"] = version
    return result


def push(client, operation):
    response = client.post(API + "/sync/push", json={"ops": [operation]})
    assert response.status_code == 200, response.text
    return response.json()["results"][0]


def test_wiki_sync_strict_cas_no_timestamp_override_and_snapshot_no_candidate(signed):
    client, db, actor = signed
    uid = str(uuid4())
    created = push(client, op(uid, payload={"slug": "sync-topic", "title": "Topic", "body_md": "original"}))
    assert created["status"] == "created"
    stale = op(uid, payload={"body_md": "future client clock"}, version=0)
    stale["client_updated_at"] = "2099-01-01T00:00:00Z"
    assert push(client, stale)["status"] == "conflict_server_won"
    assert push(client, op(uid, payload={"body_md": "missing version"}))["code"] == "BASE_VERSION_REQUIRED"
    row = db.get(PersonalWikiPage, created["server_id"])
    row.compiled_candidate_md = "NEVER_SYNC_CANDIDATE"
    row.compiled_candidate_meta_json = '{"private":"metadata"}'
    db.commit()
    items = client.get(API + "/sync/pull").json()["items"]
    snapshot = next(i for i in items if i["entity"] == "personal_wiki_page")
    assert snapshot["payload"]["has_pending_candidate"] is True
    assert "NEVER_SYNC_CANDIDATE" not in json.dumps(items)
    assert "compiled_candidate_meta_json" not in json.dumps(items)
    assert push(client, op(uid, payload={"body_md": "accepted"}, version=created["server_version"]))["status"] == "applied"


def test_tombstones_never_resurrect_normal_delete_vs_privacy_purge(signed):
    client, db, actor = signed
    uid = str(uuid4())
    initial = op(uid, payload={"slug": "private-topic", "title": "Private", "body_md": "secret"})
    first = push(client, initial)
    delete = push(client, op(uid, "delete", version=first["server_version"]))
    assert delete["status"] == "deleted"
    assert push(client, op(uid, payload={"body_md": "late"}, version=1))["code"] == "ENTITY_DELETED"
    deleted = [i for i in client.get(API + "/sync/pull").json()["items"] if i["entity"] == "personal_wiki_page"][0]
    assert deleted["payload"]["delete_reason"] == "user_delete" and deleted["payload"]["body_md"] == ""
    response = client.post(API + "/privacy/delete-request", json={"confirm": True,
                                                                 "scopes": ["personal_documents"]})
    assert response.status_code == 200, response.text
    actor.generation = response.json()["generation"]
    assert push(client, initial)["status"] == "purged"
    assert push(client, op(uid, payload={"body_md": "late"}, version=1))["code"] == "ENTITY_PURGED"
    tomb = [i for i in client.get(API + "/sync/pull").json()["items"] if i["entity"] == "personal_wiki_page"][0]
    assert tomb["payload"]["delete_reason"] == "privacy_purge"
    assert tomb["payload"]["slug"] == f"purged-{first['server_id']}"
    for key in ("title", "category", "body_md"):
        assert tomb["payload"][key] == ""


def test_wiki_batch_size_limit_and_delete_cas(signed):
    client, db, actor = signed
    batch = [op(str(uuid4()), payload={"slug": f"topic-{i}", "title": "T", "body_md": "a" * 65536}) for i in range(17)]
    response = client.post(API + "/sync/push", json={"ops": batch})
    assert response.status_code == 422 and response.json()["code"] == "WIKI_BATCH_TOO_LARGE"
    uid = str(uuid4())
    created = push(client, op(uid, payload={"slug": "delete-cas", "title": "T"}))
    assert push(client, op(uid, "delete", version=0))["status"] == "conflict_server_won"
    assert push(client, op(uid, "delete"))["code"] == "BASE_VERSION_REQUIRED"


def test_missing_preference_watermark_scans_wiki_and_composite_pull_cursor(signed):
    client, db, actor = signed
    row = PersonalWikiPage(owner_id=actor.user_id, client_uuid=str(uuid4()), slug="watermark", title="W", sync_seq=777)
    db.add(row)
    db.commit()
    db.execute(sa.delete(UserPreference).where(UserPreference.user_id == actor.user_id))
    db.commit()
    result = client.post(API + "/personal-wiki", json={"slug": "next-watermark", "title": "Next"})
    assert result.status_code == 200 and result.json()["sync_seq"] > 777
    first = client.get(API + "/sync/pull?limit=1").json()
    second = client.get(API + "/sync/pull", params={"cursor": first["next_cursor"],
                       "cursor_entity": first["next_entity"], "cursor_id": first["next_id"], "limit": 10}).json()
    assert not ({(x["entity"], x["server_id"]) for x in first["items"]} &
                {(x["entity"], x["server_id"]) for x in second["items"]})


@pytest.mark.parametrize("entry", [enter_user_write_tx, acquire_user_write_lock_in_tx])
def test_sqlite_lock_entry_actually_excludes_other_writer_after_prior_read(signed, entry):
    client, db, actor = signed
    engine = db.get_bind()
    with Session(engine) as first, Session(engine) as second:
        first.scalar(sa.text("SELECT id FROM user WHERE id=:id"), {"id": actor.user_id})
        entry(first, actor.user_id)
        second.execute(sa.text("PRAGMA busy_timeout=20"))
        with pytest.raises(sa.exc.OperationalError):
            second.execute(sa.text("UPDATE user SET display_name='competing' WHERE id=:id"), {"id": actor.user_id})
        second.rollback()
        first.rollback()
