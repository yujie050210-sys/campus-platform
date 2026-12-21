"""V13/V15: immutable provenance, same-lock confirm and full replay erasure."""
import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.agent import runtime
from app.core.clock import clock
from app.db.models import (AgentAction, AgentRun, DocumentVersion, MutationRecord, PersonalWikiPage, StudyPlan, StudyTask)
from backend.tests.test_m3d_wiki_compile import API, PASSWORD, signed, compiled_page


def preview(client, page_id, *, days=10, key="wiki-preview"):
    return client.post(f"{API}/personal-wiki/{page_id}/plan-preview", headers={"X-Idempotency-Key": key},
                       json={"exam_date": (clock.local_date() + timedelta(days=days)).isoformat(), "daily_minutes": 60})


def confirm(client, action, key="wiki-confirm"):
    return client.post(f"{API}/agent/actions/{action['id']}/confirm", headers={"X-Idempotency-Key": key},
                       json={"preview_hash": action["preview_hash"]})


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def test_preview_is_rule_based_zero_study_writes_and_confirm_syncs(signed):
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    response = preview(client, page["id"], days=180)
    assert response.status_code == 200, response.text
    action = response.json()["action"]
    assert count(db, StudyPlan) == count(db, StudyTask) == 0
    body = action["preview"]
    assert body["task_count"] == 60 and body["truncated"] and body["covered_start"] <= body["covered_end"]
    assert body["source_binding"]["sources"][0]["parser_version"] == version.parser_version
    record = db.get(MutationRecord, (actor.user_id, "agent.run", "wiki-preview"))
    assert json.loads(record.resource_refs_json) == [f"personal_wiki:{page['id']}", f"agent_action:{action['id']}"]
    result = confirm(client, action)
    assert result.status_code == 200, result.text
    db.expire_all()
    assert count(db, StudyPlan) == 1 and count(db, StudyTask) == 60
    assert any(i["entity"] == "study_plan" for i in client.get(API + "/sync/pull").json()["items"])


@pytest.mark.parametrize("change", ["wiki_version", "wiki_stale", "parser", "file_hash", "delete_source", "delete_wiki"])
def test_confirm_rechecks_provenance_and_claim_rolls_back_on_409(signed, change):
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    action = preview(client, page["id"]).json()["action"]
    if change == "wiki_version":
        client.patch(f"{API}/personal-wiki/{page['id']}", json={"expected_version": page["version"], "body_md": "changed"})
    elif change == "wiki_stale":
        db.execute(update(PersonalWikiPage).where(PersonalWikiPage.id == page["id"]).values(status="stale"))
        db.commit()
    elif change in ("parser", "file_hash"):
        values = {"parser_version": "v2"} if change == "parser" else {"file_hash": "b" * 64}
        db.execute(update(DocumentVersion).where(DocumentVersion.id == version.id).values(**values))
        db.commit()
    elif change == "delete_source":
        client.delete(f"{API}/personal-documents/{doc.id}")
    else:
        client.delete(f"{API}/personal-wiki/{page['id']}")
    result = confirm(client, action)
    assert result.status_code == 409, result.text
    db.expire_all()
    assert count(db, StudyPlan) == count(db, StudyTask) == 0
    assert db.get(MutationRecord, (actor.user_id, "agent.confirm", "wiki-confirm")) is None


@pytest.mark.parametrize("trigger", ["document", "wiki", "purge"])
def test_all_derivation_objects_scrubbed_including_mutation_replays_but_study_retained(signed, trigger):
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    first = preview(client, page["id"]).json()["action"]
    assert confirm(client, first).status_code == 200
    pending = preview(client, page["id"], key="wiki-preview-pending").json()["action"]
    if trigger == "document":
        assert client.delete(f"{API}/personal-documents/{doc.id}").status_code == 200
    elif trigger == "wiki":
        assert client.delete(f"{API}/personal-wiki/{page['id']}").status_code == 200
    else:
        assert client.post(API + "/privacy/delete-request", json={"confirm": True,
                                                                 "scopes": ["personal_documents"]}).status_code == 200
    from app.db.models import User
    actor.generation = db.get(User, actor.user_id, populate_existing=True).workspace_generation
    db.expire_all()
    for ident in (first["id"], pending["id"]):
        row = db.get(AgentAction, ident)
        assert json.loads(row.payload_json)["scrubbed"] is True and row.summary == ""
        run = db.get(AgentRun, row.run_id)
        assert run.message == run.reply == ""
    assert db.get(AgentAction, pending["id"]).status == "cancelled"
    for action, key in (("agent.run", "wiki-preview"), ("agent.run", "wiki-preview-pending"), ("agent.confirm", "wiki-confirm")):
        record = db.get(MutationRecord, (actor.user_id, action, key))
        assert record.status == "invalidated" and json.loads(record.result_json)["scrubbed"] is True
        assert all(word not in record.result_json for word in ("source_binding", "preview", "Synthetic topic", "document_id"))
    assert count(db, StudyPlan) == 1 and count(db, StudyTask) > 0
    result = client.post(API + "/privacy/delete-request", json={"confirm": True, "scopes": ["study"]})
    assert result.status_code == 200
    assert count(db, StudyPlan) == count(db, StudyTask) == 0


def test_source_validation_and_plan_creation_hold_same_user_transaction_lock(signed, monkeypatch):
    from app.core import db_locks
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    action = preview(client, page["id"]).json()["action"]
    events = []
    lock = db_locks.acquire_user_write_lock_in_tx
    check = runtime._validate_wiki_binding
    create = runtime.study.create_plan

    def locked(session, user_id):
        events.append(("lock", session.get_transaction()))
        return lock(session, user_id)

    def checked(who, session, binding):
        events.append(("check", session.get_transaction()))
        return check(who, session, binding)

    def created(who, session, *args, **kwargs):
        events.append(("write", session.get_transaction()))
        return create(who, session, *args, **kwargs)

    monkeypatch.setattr(db_locks, "acquire_user_write_lock_in_tx", locked)
    monkeypatch.setattr(runtime, "_validate_wiki_binding", checked)
    monkeypatch.setattr(runtime.study, "create_plan", created)
    assert confirm(client, action).status_code == 200
    assert [name for name, tx in events] == ["lock", "check", "write"]
    assert events[0][1] is events[1][1] is events[2][1]


@pytest.mark.parametrize("with_preview_key", [False, True])
def test_privacy_repurge_scrubs_later_confirm_replay_of_already_scrubbed_preview(signed, with_preview_key):
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    response = (preview(client, page["id"]) if with_preview_key else client.post(
        f"{API}/personal-wiki/{page['id']}/plan-preview",
        json={"exam_date": (clock.local_date() + timedelta(days=10)).isoformat(), "daily_minutes": 60}))
    action = response.json()["action"]
    assert confirm(client, action).status_code == 200
    assert client.delete(f"{API}/personal-wiki/{page['id']}").status_code == 200
    # The confirmed study plan remains replayable, but its new replay cache
    # must still be discoverable after the old preview binding was erased.
    assert confirm(client, action, key="wiki-confirm-after-delete").status_code == 200
    result = client.post(API + "/privacy/delete-request", json={"confirm": True,
                                                                 "scopes": ["personal_documents"]})
    assert result.status_code == 200
    db.expire_all()
    record = db.get(MutationRecord, (actor.user_id, "agent.confirm", "wiki-confirm-after-delete"))
    assert record.status == "invalidated"
    assert json.loads(record.result_json) == {"scrubbed": True, "reason": "privacy_purge"}
    assert json.loads(db.get(AgentAction, action["id"]).payload_json)["reason"] == "privacy_purge"
    assert count(db, StudyPlan) == 1


@pytest.mark.parametrize("trigger", ["purge", "document", "wiki"])
def test_replay_rechecks_record_after_cleanup_commits_at_user_lock(signed, monkeypatch, trigger):
    from sqlalchemy.orm import Session
    from app.core import db_locks
    from app.core.errors import AppError
    from app.knowledge import service as knowledge
    from app.privacy.routes import _invalidate_mutations
    from app.wiki import service as wiki
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    action = preview(client, page["id"]).json()["action"]
    assert confirm(client, action).status_code == 200
    doc_id, page_id, action_id = doc.id, page["id"], action["id"]
    db.rollback()
    original_lock = db_locks.acquire_user_write_lock_in_tx
    cleanup_committed = []
    with Session(db.get_bind()) as confirming:
        # Keep a strong reference so an ordinary db.get would return stale ORM state.
        cached = confirming.get(MutationRecord, (actor.user_id, "agent.confirm", "wiki-confirm"))
        assert cached.status == "active" and "source_binding" in cached.result_json

        def interleaved_lock(session, user_id):
            if session is confirming:
                with Session(db.get_bind()) as deleting:
                    db_locks.enter_user_write_tx(deleting, user_id)
                    if trigger == "purge":
                        wiki.privacy_purge(deleting, user_id)
                        _invalidate_mutations(deleting, user_id)
                    elif trigger == "document":
                        knowledge.delete_personal_document(actor, deleting, doc_id, None)
                    else:
                        wiki.delete_page(deleting, wiki.owned(deleting, user_id, page_id))
                    deleting.commit()
                cleanup_committed.append(trigger)
            return original_lock(session, user_id)

        monkeypatch.setattr(db_locks, "acquire_user_write_lock_in_tx", interleaved_lock)
        with pytest.raises(AppError) as error:
            runtime.confirm_action(actor, confirming, action_id, action["preview_hash"], "wiki-confirm")
        assert error.value.status_code == 409
        assert error.value.code == "MUTATION_KEY_INVALID"
        confirming.rollback()
    assert cleanup_committed == [trigger]
    db.expire_all()
    record = db.get(MutationRecord, (actor.user_id, "agent.confirm", "wiki-confirm"))
    assert record.status == "invalidated" and json.loads(record.result_json)["scrubbed"]
    assert count(db, StudyPlan) == 1


@pytest.mark.parametrize("change,code", [("fingerprint", "MUTATION_KEY_CONFLICT"),
    ("empty", "MUTATION_IN_PROGRESS"), ("scrubbed", "MUTATION_KEY_INVALID"),
    ("missing", "MUTATION_KEY_INVALID"), ("expired", "MUTATION_KEY_EXPIRED")])
def test_replay_uses_locked_fresh_record_not_claim_snapshot(signed, monkeypatch, change, code):
    from sqlalchemy.orm import Session
    from app.core import db_locks
    from app.core.errors import AppError
    client, db, actor = signed
    doc, version, page = compiled_page(client, db, actor)
    action = preview(client, page["id"]).json()["action"]
    assert confirm(client, action).status_code == 200
    db.rollback()
    original_lock = db_locks.acquire_user_write_lock_in_tx
    with Session(db.get_bind()) as confirming:
        cached = confirming.get(MutationRecord, (actor.user_id, "agent.confirm", "wiki-confirm"))

        def changed_record(session, user_id):
            if session is confirming:
                with Session(db.get_bind()) as writer:
                    row = writer.get(MutationRecord, (user_id, "agent.confirm", "wiki-confirm"))
                    if change == "missing":
                        writer.delete(row)
                    elif change == "fingerprint":
                        row.request_hash = "0" * 64
                    elif change == "expired":
                        row.expires_at = clock.now().replace(tzinfo=None) - timedelta(seconds=1)
                    else:
                        row.result_json = "" if change == "empty" else '{"scrubbed":true}'
                    writer.commit()
            return original_lock(session, user_id)

        monkeypatch.setattr(db_locks, "acquire_user_write_lock_in_tx", changed_record)
        with pytest.raises(AppError) as error:
            runtime.confirm_action(actor, confirming, action["id"], action["preview_hash"], "wiki-confirm")
        assert error.value.code == code and error.value.status_code == 409
        confirming.rollback()
        assert cached is not None
