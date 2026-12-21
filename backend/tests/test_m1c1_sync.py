"""M1-C1 v5: observable push/pull, watermarks, HTTP and privacy regressions.

Only synthetic users and the conftest-owned empty database are used.
Each test names the contract branch whose removal must make it fail.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from tests.owner_support import Actor
from app.auth.service import hash_password
from app.core.clock import clock
from app.core.db import SessionLocal
from app.db.models import (DailyCheckin, FocusInterval, FocusSession, StudyPlan,
                           StudyTask, SyncOpLog, TaskEvent, User, UserPreference)

API = "/api/v1"
PASSWORD = "m1c1-synthetic-password-2026"


@pytest.fixture(autouse=True)
def reset_shared_state(monkeypatch):
    from app.core import redis_bus
    monkeypatch.setattr(redis_bus, "_bus_singleton", None)
    yield


@pytest.fixture
def auth(client, db_session):
    user = User(username="m1c1_synthetic", password_hash=hash_password(PASSWORD),
                role="student", status="active", display_name="同步测试",
                department="测试", grade="2026", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(user)
    db_session.commit()
    uid = user.id
    response = __import__('tests.owner_support', fromlist=['launch_response']).launch_response(client, user.username)
    assert response.status_code == 200, response.text
    headers = {"Origin": "http://127.0.0.1:8000", "X-CSRF-Token": response.json()["csrf_token"]}
    db_session.rollback()
    return uid, headers


def op(entity="study_task", payload=None, **extra):
    return {"op_id": str(uuid4()), "client_uuid": str(uuid4()), "entity": entity,
            "action": "upsert", "payload": payload if payload is not None else task_data(), **extra}


def task_data(**extra):
    return {"title": "离线任务", "scheduled_date": clock.local_date().isoformat(), **extra}


def plan_data(**extra):
    today = clock.local_date().isoformat()
    return {"title": "离线计划", "start_date": today, "end_date": today, **extra}


def push(client, auth, *ops):
    response = client.post(API + "/sync/push", headers=auth[1], json={"ops": list(ops)})
    assert response.status_code == 200, response.text
    return response.json()


def pull(client, **params):
    response = client.get(API + "/sync/pull", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def row(db, model, uid, uuid=None):
    db.expire_all()
    owner = model.user_id if model in (UserPreference, DailyCheckin) else model.owner_id
    stmt = select(model).where(owner == uid)
    if uuid is not None:
        stmt = stmt.where(model.client_uuid == uuid)
    result = db.scalar(stmt)
    db.rollback()
    return result


def test_d1_replay_same_batch_and_changed_payload_no_extra_write(client, db_session, auth):
    first = op()
    result = push(client, auth, first, first)
    assert [r["status"] for r in result["results"]] == ["created", "replayed"]
    again = push(client, auth, {**first, "payload": task_data(title="不得覆盖")})
    assert again["results"][0]["status"] == "replayed"
    assert again["cursor"] is None
    assert row(db_session, StudyTask, auth[0]).title == "离线任务"
    logs = db_session.scalars(select(SyncOpLog)).all()
    assert len(logs) == 1
    assert not ({"title", "payload", "server_snapshot"} & json.loads(logs[0].result_json).keys())


def test_d1_batch_shape_identity_and_entity_422_without_logs(client, db_session, auth):
    good = op()
    bad_ops = [None, [], [good] * 101, [{k: v for k, v in good.items() if k != "op_id"}],
               [{k: v for k, v in good.items() if k != "client_uuid"}]]
    bad_ops += [[{**good, field: value}] for field in ("op_id", "client_uuid")
                for value in ("", "x" * 37, 1, None)]
    bad_ops += [[{**good, "entity": value}] for value in (None, "bogus", "x" * 33)]
    for ops in bad_ops:
        response = client.post(API + "/sync/push", headers=auth[1], json={"ops": ops})
        assert response.status_code == 422, response.text
    assert db_session.scalar(select(func.count()).select_from(SyncOpLog)) == 0


def test_d1_per_op_validation_rejects_without_advancing_watermark(client, db_session, auth):
    bad = [op(payload={"id": 1}), op(payload={}), op(payload=task_data(priority="urgent")),
           op("study_plan", plan_data(daily_minutes=601)),
           op("focus_session", {"started_at": "2026-11-22T00:00:00Z", "target_minutes": 181}),
           op(action="unknown"), op("focus_session", {}, action="delete"),
           op(client_updated_at="bad-time"), op(base_version=True), op(base_version=False),
           op(payload=task_data(completed_local_date="9999-01-01"))]
    result = push(client, auth, *bad)
    assert all(r["status"] == "rejected" for r in result["results"])
    assert result["results"][0]["code"] == "PAYLOAD_FIELD_FORBIDDEN"
    assert result["results"][6]["code"] == "ACTION_NOT_ALLOWED"
    assert result["cursor"] is None
    assert row(db_session, UserPreference, auth[0]) is None
    assert db_session.scalar(select(func.count()).select_from(SyncOpLog)) == len(bad)


def test_d1_three_state_machine_classes_and_missing_base(client, auth):
    task = op()
    focus = op("focus_session", {"started_at": "2026-11-22T00:00:00Z"})
    check = op("daily_checkin", {"local_date": clock.local_date().isoformat()}, base_version=9)
    assert [r["status"] for r in push(client, auth, task, focus, check)["results"]] == ["created"] * 3
    result = push(client, auth, {**task, "op_id": str(uuid4()), "payload": {"title": "编辑"}},
                  {**focus, "op_id": str(uuid4()), "payload": {}, "client_updated_at": "2099-01-01T00:00:00Z"},
                  {**check, "op_id": str(uuid4()), "payload": check["payload"]})
    assert [r["status"] for r in result["results"]] == ["rejected", "rejected", "merged"]
    assert result["results"][0]["code"] == result["results"][1]["code"] == "BASE_VERSION_REQUIRED"


def test_d2_focus_cas_intervals_rebuilt_and_fallback(client, db_session, auth):
    focus = op("focus_session", {"started_at": "2026-11-22T00:00:00Z", "status": "completed",
                                 "ended_at": "2026-11-22T00:30:00Z", "accumulated_seconds": 1500})
    first = push(client, auth, focus)["results"][0]
    assert first["status"] == "created"
    session = row(db_session, FocusSession, auth[0])
    assert session.target_minutes == 25
    intervals = db_session.scalars(select(FocusInterval)).all()
    assert len(intervals) == 1 and (intervals[0].end_at - intervals[0].start_at).total_seconds() == 1500
    db_session.rollback()
    edited = {**focus, "op_id": str(uuid4()), "base_version": 1, "payload": {"intervals": [
        {"start_at": "2026-11-22T00:00:00Z", "end_at": "2026-11-22T00:10:00Z"},
        {"start_at": "2026-11-22T00:15:00Z", "end_at": "2026-11-22T00:30:00Z"}]}}
    assert push(client, auth, edited)["results"][0]["server_version"] == 2
    db_session.expire_all()
    assert len(db_session.scalars(select(FocusInterval)).all()) == 2
    db_session.rollback()
    stale = push(client, auth, {**edited, "op_id": str(uuid4())})
    assert stale["results"][0]["status"] == "conflict_server_won"
    assert stale["cursor"] is None


def test_d2_checkin_day_merge_uuid_collision_and_http_idempotence(client, db_session, auth):
    yesterday = clock.local_date() - timedelta(days=1)
    first = op("daily_checkin", {"local_date": yesterday.isoformat(), "note": "一", "share_note": True})
    second = op("daily_checkin", {"local_date": yesterday.isoformat(), "note": "二", "share_note": False})
    result = push(client, auth, first, second)
    assert result["results"][1]["status"] == "merged"
    assert result["results"][1]["server_client_uuid"] == first["client_uuid"]
    collide = {**first, "op_id": str(uuid4()), "payload": {"local_date": (yesterday - timedelta(days=1)).isoformat(), "note": "三"}}
    assert push(client, auth, collide)["results"][0]["status"] == "merged"
    stored = row(db_session, DailyCheckin, auth[0])
    assert stored.local_date == yesterday and stored.note == "三" and stored.share_note is False
    for note in ("首条", "不合并"):
        response = client.post(API + "/checkins", headers=auth[1], json={"note": note, "share_note": False})
        assert response.status_code == 200, response.text
    db_session.expire_all()
    today = db_session.scalar(select(DailyCheckin).where(DailyCheckin.local_date == clock.local_date()))
    assert today.note == "首条"


def test_d3_task_cas_lww_timezone_cap_and_snapshot_not_logged(client, db_session, auth):
    task = op()
    push(client, auth, task)
    update = {**task, "op_id": str(uuid4()), "base_version": 1, "payload": {"title": "CAS"}}
    assert push(client, auth, update)["results"][0]["status"] == "applied"
    lost = push(client, auth, {**update, "op_id": str(uuid4())})
    assert lost["results"][0]["status"] == "conflict_server_won"
    assert lost["results"][0]["server_snapshot"]["payload"]["title"] == "CAS"
    latest = push(client, auth, {**update, "op_id": str(uuid4()), "client_updated_at": "2099-01-01T08:00:00+08:00", "payload": {"title": "LWW"}})
    assert latest["results"][0]["status"] == "applied_lww"
    assert row(db_session, StudyTask, auth[0]).version == 3
    assert "server_snapshot" not in db_session.scalars(select(SyncOpLog.result_json)).all()[-2]


def test_d3_preferences_get_bootstrap_patch_and_push_versions(client, db_session, auth):
    task = StudyTask(owner_id=auth[0], title="存量", scheduled_date=clock.local_date(), sync_seq=70)
    db_session.add(task)
    db_session.commit()
    assert client.get(API + "/settings/preferences").status_code == 200
    pref = row(db_session, UserPreference, auth[0])
    assert pref.version == 1 and pref.sync_seq == 71
    assert any(i["entity"] == "user_preference" for i in pull(client, cursor=70)["items"])
    client.get(API + "/settings/preferences")
    assert row(db_session, UserPreference, auth[0]).sync_seq == 71
    response = client.patch(API + "/settings/preferences", headers=auth[1], json={"theme_mode": "dark"})
    assert response.status_code == 200 and response.json()["version"] == 2
    assert row(db_session, UserPreference, auth[0]).sync_seq == 72


def test_d3_patch_missing_preference_starts_at_version_two(client, db_session, auth):
    response = client.patch(API + "/settings/preferences", headers=auth[1], json={"theme_mode": "dark"})
    assert response.status_code == 200, response.text
    assert response.json()["version"] == 2
    assert row(db_session, UserPreference, auth[0]).sync_seq == 1


def test_d3_push_preference_insert_one_and_updated_at_new_lww_base(client, db_session, auth, monkeypatch):
    from app.sync import routes
    pref = op("user_preference", {"theme_mode": "dark"})
    assert push(client, auth, pref)["results"][0]["server_version"] == 1
    before = row(db_session, UserPreference, auth[0]).updated_at
    later = clock.now() + timedelta(seconds=10)
    monkeypatch.setattr(routes, "utcnow", lambda: later.replace(tzinfo=None))
    first = {**pref, "op_id": str(uuid4()), "base_version": 0,
             "client_updated_at": (later - timedelta(seconds=1)).isoformat(), "payload": {"theme_mode": "light"}}
    assert push(client, auth, first)["results"][0]["status"] == "applied_lww"
    stored = row(db_session, UserPreference, auth[0])
    assert stored.updated_at > before
    second = push(client, auth, {**first, "op_id": str(uuid4()), "payload": {"theme_mode": "system"}})
    assert second["results"][0]["status"] == "conflict_server_won"
    assert row(db_session, UserPreference, auth[0]).theme_mode == "light"


def test_d4_plan_delete_cascade_versions_unique_sequences_and_tombstones(client, db_session, auth):
    plan = op("study_plan", plan_data())
    a, b = op(payload=task_data(plan_client_uuid=plan["client_uuid"])), op(payload=task_data(plan_client_uuid=plan["client_uuid"]))
    push(client, auth, plan, a, b)
    result = push(client, auth, {**plan, "op_id": str(uuid4()), "action": "delete", "base_version": 1, "payload": {}})
    assert result["results"][0]["status"] == "deleted"
    stored = row(db_session, StudyPlan, auth[0])
    assert stored.deleted_at is not None and stored.version == 2
    tasks = db_session.scalars(select(StudyTask)).all()
    assert all(t.plan_id is None and t.version == 2 for t in tasks)
    assert len({stored.sync_seq, *(t.sync_seq for t in tasks)}) == 3
    db_session.rollback()
    assert any(i["deleted"] for i in pull(client)["items"] if i["entity"] == "study_plan")
    assert push(client, auth, {**plan, "op_id": str(uuid4()), "action": "delete", "payload": {}})["cursor"] is None
    rejected = push(client, auth, {**plan, "op_id": str(uuid4()), "base_version": 2})
    assert rejected["results"][0]["code"] == "ENTITY_DELETED"


def test_d4_delete_cas_never_lww_and_missing_entity_branches(client, db_session, auth):
    task = op()
    push(client, auth, task)
    stale = push(client, auth, {**task, "op_id": str(uuid4()), "action": "delete", "payload": {},
                                "base_version": 99, "client_updated_at": "2099-01-01T00:00:00Z"})
    assert stale["results"][0]["status"] == "conflict_server_won" and stale["cursor"] is None
    assert row(db_session, StudyTask, auth[0]).deleted_at is None
    assert push(client, auth, {**task, "op_id": str(uuid4()), "action": "delete", "payload": {}})["results"][0]["status"] == "deleted"
    missing = push(client, auth, op(base_version=1), op(action="delete", payload={}))
    assert missing["results"][0]["code"] == "ENTITY_NOT_FOUND"
    assert missing["results"][1]["status"] == "already_deleted"


def test_d4_soft_deleted_http_visibility_and_archived_task_guard(client, db_session, auth):
    plan, task = op("study_plan", plan_data()), op()
    result = push(client, auth, plan, task)
    pid, tid = (r["server_id"] for r in result["results"])
    push(client, auth, {**plan, "op_id": str(uuid4()), "action": "delete", "payload": {}},
         {**task, "op_id": str(uuid4()), "action": "delete", "payload": {}})
    assert client.get(API + f"/plans/{pid}").status_code == 404
    assert client.get(API + "/plans").json()["items"] == []
    assert client.get(API + "/tasks").json()["items"] == []
    assert client.post(API + "/focus/sessions", headers=auth[1], json={"duration_minutes": 25, "task_id": tid}).status_code == 404
    archived = op("study_plan", plan_data())
    linked = op(payload=task_data(plan_client_uuid=archived["client_uuid"]))
    created = push(client, auth, archived, linked)
    push(client, auth, {**archived, "op_id": str(uuid4()), "base_version": 1, "payload": {"status": "archived"}})
    tid = created["results"][1]["server_id"]
    blocked = client.patch(API + f"/tasks/{tid}", headers=auth[1], json={"title": "禁止", "expected_version": 1})
    assert blocked.status_code == 409 and blocked.json()["code"] == "PLAN_ARCHIVED"
    assert push(client, auth, {**linked, "op_id": str(uuid4()), "action": "delete", "payload": {}})["results"][0]["status"] == "deleted"


def test_d5_zero_sequence_composite_paging_null_uuid_and_empty_echo(client, db_session, auth):
    for title in ("a", "b", "c"):
        db_session.add(StudyTask(owner_id=auth[0], title=title, scheduled_date=clock.local_date()))
    db_session.commit()
    seen, params = [], {"cursor": -1, "limit": 1}
    while True:
        page = pull(client, **params)
        seen.extend(i["server_id"] for i in page["items"])
        assert all(i["client_uuid"] is None for i in page["items"])
        if not page["has_more"]:
            break
        params = {"cursor": page["next_cursor"], "cursor_entity": page["next_entity"], "cursor_id": page["next_id"], "limit": 1}
    assert len(seen) == len(set(seen)) == 3
    assert pull(client, cursor=0)["items"] == []
    empty = pull(client, cursor=99)
    assert empty["next_cursor"] == 99 and "next_entity" not in empty and "next_id" not in empty
    assert len(pull(client, limit=0)["items"]) == 1
    assert len(pull(client, limit=999)["items"]) == 3


def test_d5_incomplete_cursor_rejected(client, auth):
    for params in ({"cursor": 1, "cursor_entity": "study_task"}, {"cursor": 1, "cursor_id": 1}):
        response = client.get(API + "/sync/pull", params=params)
        assert response.status_code == 422 and response.json()["code"] == "INCOMPLETE_CURSOR"


def test_d5_watermark_tail_and_push_last_business_write_cursor(client, auth):
    a, b = op(), op("study_plan", plan_data())
    result = push(client, auth, a, b)
    assert result["next_entity"] == "study_plan" and result["next_id"] == result["results"][1]["server_id"]
    all_items, params = [], {"limit": 1}
    while True:
        page = pull(client, **params)
        all_items += page["items"]
        if not page["has_more"]:
            break
        params = {"cursor": page["next_cursor"], "cursor_entity": page["next_entity"], "cursor_id": page["next_id"], "limit": 1}
    assert [i["entity"] for i in all_items] == ["study_task", "study_plan", "user_preference"]
    assert all_items[-1]["client_uuid"] is None


def test_d6_http_writers_keys_sequences_and_hard_delete_watermark(client, db_session, auth):
    headers = auth[1]
    response = client.post(API + "/plans", headers=headers, json={**plan_data(), "tasks": [{"title": " "}, task_data()]})
    assert response.status_code == 200, response.text
    created = response.json()
    plan = row(db_session, StudyPlan, auth[0])
    task = row(db_session, StudyTask, auth[0])
    assert (plan.sync_seq, task.sync_seq) == (1, 2) and plan.client_uuid and task.client_uuid
    for suffix in ("complete", "reopen", "archive"):
        current = row(db_session, StudyTask, auth[0])
        response = client.post(API + f"/tasks/{current.id}/{suffix}", headers=headers, json={"expected_version": current.version})
        assert response.status_code == 200, response.text
    assert row(db_session, StudyTask, auth[0]).sync_seq == 5
    response = client.request("DELETE", API + f"/plans/{created['plan']['id']}", headers=headers, json={"expected_version": 1})
    assert response.status_code == 200, response.text
    assert row(db_session, StudyTask, auth[0]).sync_seq == 6
    fresh = push(client, auth, op())
    assert fresh["cursor"] == 7


def test_d6_delete_empty_plan_does_not_create_watermark(client, db_session, auth):
    plan = StudyPlan(owner_id=auth[0], title="存量", start_date=clock.local_date(), end_date=clock.local_date())
    db_session.add(plan)
    db_session.commit()
    pid = plan.id
    db_session.rollback()
    response = client.request("DELETE", API + f"/plans/{pid}", headers=auth[1], json={"expected_version": 1})
    assert response.status_code == 200, response.text
    assert row(db_session, UserPreference, auth[0]) is None


def test_d6_concurrent_http_task_checkin_and_push_checkins(client, db_session, auth):
    from fastapi.testclient import TestClient
    from app.main import app
    cookies = dict(client.cookies)
    barrier = Barrier(2)
    def worker(kind):
        with __import__('tests.owner_support', fromlist=['peer_client']).peer_client(client) as other:
            other.cookies.update(cookies)
            barrier.wait(timeout=10)
            path, payload = ("/tasks", task_data()) if kind == "task" else ("/checkins", {"note": "并发", "share_note": False})
            response = other.post(API + path, headers=auth[1], json=payload)
            return response.status_code, response.text
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, ("task", "checkin")))
    assert all(status == 200 for status, _ in results), results
    barrier = Barrier(2)
    def sync_worker(offset):
        with __import__('tests.owner_support', fromlist=['peer_client']).peer_client(client) as other:
            other.cookies.update(cookies)
            barrier.wait(timeout=10)
            return push(other, auth, op("daily_checkin", {"local_date": (clock.local_date() - timedelta(days=offset)).isoformat()}))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(sync_worker, (1, 2)))
    seqs = [i["sync_seq"] for i in pull(client)["items"] if i["entity"] != "user_preference"]
    assert len(seqs) == len(set(seqs)) == 4


def test_d6_focus_start_transition_concurrent_with_push(client, auth):
    from fastapi.testclient import TestClient
    from app.main import app
    cookies = dict(client.cookies)
    def race(http_path, body):
        barrier = Barrier(2)
        def worker(is_http):
            with __import__('tests.owner_support', fromlist=['peer_client']).peer_client(client) as other:
                other.cookies.update(cookies)
                barrier.wait(timeout=10)
                if is_http:
                    response = other.post(API + http_path, headers=auth[1], json=body)
                else:
                    response = other.post(API + "/sync/push", headers=auth[1], json={"ops": [op("focus_session", {"started_at": "2026-11-22T00:00:00Z", "status": "completed"})]})
                return response.status_code, response.json()
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(worker, (True, False)))
    started = race("/focus/sessions", {"duration_minutes": 25})
    assert all(s == 200 for s, _ in started), started
    sid = started[0][1]["id"]
    paused = race(f"/focus/sessions/{sid}/transition", {"action": "pause", "expected_version": 1})
    assert all(s == 200 for s, _ in paused), paused
    seqs = [i["sync_seq"] for i in pull(client)["items"] if i["entity"] == "focus_session"]
    assert len(seqs) == len(set(seqs)) == 3


def test_d6_stale_current_list_today_settlement_pulled(client, db_session, auth):
    for endpoint in ("/focus/sessions/current", "/focus/sessions", "/today"):
        response = client.post(API + "/focus/sessions", headers=auth[1], json={"duration_minutes": 25})
        assert response.status_code == 200, response.text
        sid = response.json()["id"]
        session = db_session.get(FocusSession, sid)
        session.last_resumed_at = clock.now().replace(tzinfo=None) - timedelta(hours=2)
        session.started_at = session.last_resumed_at
        segment = db_session.scalar(select(FocusInterval).where(FocusInterval.session_id == sid))
        segment.start_at = segment.end_at = session.last_resumed_at
        db_session.commit()
        old_seq = session.sync_seq
        db_session.rollback()
        assert client.get(API + endpoint).status_code == 200
        changed = [i for i in pull(client, cursor=old_seq)["items"] if i["entity"] == "focus_session" and i["server_id"] == sid]
        assert len(changed) == 1 and changed[0]["version"] == 2


def test_d6_privacy_purged_replay_preserves_preference_and_watermark(client, db_session, auth):
    task, pref = op(), op("user_preference", {"theme_mode": "dark"})
    before = push(client, auth, task, pref)["cursor"]
    response = client.post(API + "/privacy/delete-request", headers=auth[1], json={"confirm": True, "scopes": ["study"]})
    assert response.status_code == 200, response.text
    auth[1]['X-Workspace-Generation'] = str(response.json()['generation'])
    client.headers['X-Workspace-Generation'] = str(response.json()['generation'])
    assert push(client, auth, task)["results"][0]["status"] == "purged"
    assert push(client, auth, pref)["results"][0]["status"] == "replayed"
    assert db_session.scalar(select(func.count()).select_from(StudyTask)) == 0
    db_session.rollback()
    assert push(client, auth, op())["cursor"] > before


def test_d7_reference_resolution_validation_and_explicit_unbind(client, db_session, auth):
    plan = op("study_plan", plan_data())
    task = op(payload=task_data(plan_client_uuid=plan["client_uuid"]))
    result = push(client, auth, plan, task)
    assert row(db_session, StudyTask, auth[0]).plan_id == result["results"][0]["server_id"]
    changed = {**task, "op_id": str(uuid4()), "base_version": 1, "payload": {"plan_client_uuid": None}}
    assert push(client, auth, changed)["results"][0]["status"] == "applied"
    assert row(db_session, StudyTask, auth[0]).plan_id is None
    missing_plan = op("study_plan", plan_data())
    before_plan = op(payload=task_data(plan_client_uuid=missing_plan["client_uuid"]))
    push(client, auth, before_plan, missing_plan)
    assert row(db_session, StudyTask, auth[0], before_plan["client_uuid"]).plan_id is None
    for status, code in (("archived", "PLAN_ARCHIVED"), ("deleted", "PLAN_DELETED")):
        patch = {"action": "delete", "payload": {}} if status == "deleted" else {"base_version": 1, "payload": {"status": "archived"}}
        push(client, auth, {**plan, "op_id": str(uuid4()), **patch})
        new_task = op(payload=task_data(plan_client_uuid=plan["client_uuid"]))
        moved = {**task, "op_id": str(uuid4()), "base_version": 2, "payload": {"plan_client_uuid": plan["client_uuid"]}}
        rejected = push(client, auth, new_task, moved)
        assert all(r["code"] == code for r in rejected["results"])
        assert row(db_session, StudyTask, auth[0], new_task["client_uuid"]) is None
        assert row(db_session, StudyTask, auth[0], task["client_uuid"]).plan_id is None


def test_d7_done_transitions_once_fields_completion_time_and_event_day(client, db_session, auth):
    yesterday = clock.local_date() - timedelta(days=1)
    task = op()
    push(client, auth, task)
    moment = clock.local_midnight(yesterday) + timedelta(hours=2)
    change = {**task, "op_id": str(uuid4()), "base_version": 1, "client_updated_at": moment.isoformat(),
              "payload": {"status": "done", "title": "已完成更新", "kind": "deadline", "due_at": moment.isoformat(),
                          "completed_local_date": yesterday.isoformat(), "estimated_minutes": 40}}
    result = push(client, auth, change)
    stored = row(db_session, StudyTask, auth[0])
    assert (stored.version, stored.sync_seq, stored.title, stored.kind, stored.estimated_minutes) == (2, 2, "已完成更新", "deadline", 40)
    assert stored.completed_at == stored.due_at == moment.replace(tzinfo=None)
    event = db_session.scalar(select(TaskEvent))
    assert event.local_date == yesterday
    db_session.rollback()
    assert result["cursor"] == 2
    summary = client.get(API + "/study/summary", params={"start": yesterday.isoformat(), "end": clock.local_date().isoformat()}).json()
    assert summary["days"][0]["tasks_done"] == 1 and summary["days"][-1]["tasks_done"] == 0
    from app.tracks.service import overview
    actor = Actor(auth[0], "student", 0, "active", "x", "x", "", "")
    assert overview(actor, db_session, clock.local_date())["heat"][-2:] == [1, 0]
    db_session.rollback()
    reopened = push(client, auth, {**task, "op_id": str(uuid4()), "base_version": 2, "payload": {"status": "todo", "title": "重开", "kind": "task", "due_at": None}})
    assert reopened["results"][0]["server_version"] == 3
    assert row(db_session, StudyTask, auth[0]).completed_at is None


def test_d7_archived_to_done_and_new_done_event_fallback(client, db_session, auth):
    task = op(payload=task_data(status="archived"))
    push(client, auth, task)
    yesterday = clock.local_date() - timedelta(days=1)
    patch = {**task, "op_id": str(uuid4()), "base_version": 1, "client_updated_at": clock.local_midnight(yesterday).isoformat(),
             "payload": {"status": "done", "title": "归档后完成"}}
    assert push(client, auth, patch)["results"][0]["status"] == "applied"
    assert row(db_session, StudyTask, auth[0]).version == 2
    fresh = op(payload=task_data(status="done"), client_updated_at="2099-01-01T00:00:00Z")
    push(client, auth, fresh)
    events = db_session.scalars(select(TaskEvent).order_by(TaskEvent.id)).all()
    assert [e.local_date for e in events] == [yesterday, clock.local_date()]
    db_session.rollback()
    stored = row(db_session, StudyTask, auth[0], fresh["client_uuid"])
    assert stored.completed_at <= clock.now().replace(tzinfo=None)
    assert push(client, auth, {**fresh, "op_id": str(uuid4()), "base_version": 1, "payload": {"title": "仅改标题", "completed_local_date": yesterday.isoformat()}})["results"][0]["status"] == "applied"
    assert db_session.scalar(select(func.count()).select_from(TaskEvent)) == 2


def test_d7_focus_stats_and_deleted_task_reference_falls_back(client, db_session, auth, monkeypatch):
    moment = clock.local_midnight(clock.local_date()) + timedelta(hours=12)
    monkeypatch.setattr(clock, 'now', lambda: moment)
    task = op()
    push(client, auth, task)
    push(client, auth, {**task, "op_id": str(uuid4()), "action": "delete", "payload": {}})
    start = clock.local_midnight(clock.local_date()) + timedelta(hours=1)
    focus = op("focus_session", {"task_client_uuid": task["client_uuid"], "status": "completed", "started_at": start.isoformat(),
                                 "ended_at": (start + timedelta(minutes=25)).isoformat(), "accumulated_seconds": 1500})
    push(client, auth, focus)
    assert row(db_session, FocusSession, auth[0]).task_id is None
    summary = client.get(API + "/study/summary").json()
    assert summary["totals"]["focus_seconds"] == 1500 and summary["totals"]["full_pomodoros"] == 1


def test_d4_filters_today_summary_tracks_counts_titles_and_agent_candidates(client, db_session, auth):
    from app.agent import runtime
    from app.core.errors import AppError
    from app.study import service, focus, summary
    actor = Actor(auth[0], "student", 0, "active", "x", "x", "", "")
    plan = op("study_plan", plan_data())
    live = op(payload=task_data(plan_client_uuid=plan["client_uuid"], title="保留任务"))
    gone = op(payload=task_data(plan_client_uuid=plan["client_uuid"], title="删除任务"))
    push(client, auth, plan, live, gone)
    push(client, auth, {**gone, "op_id": str(uuid4()), "action": "delete", "payload": {}})
    pid = row(db_session, StudyPlan, auth[0]).id
    detail = client.get(API + f"/plans/{pid}").json()
    assert detail["plan"]["task_total"] == 1 and len(detail["groups"][0]["tasks"]) == 1
    today = client.get(API + "/today").json()
    assert [t["title"] for t in today["tasks"]] == ["保留任务"]
    assert today["summary"]["totals"]["todo_tasks"] == 1
    assert client.get(API + "/tracks/overview").status_code == 404
    # A legacy inconsistent reference still must never expose a deleted title.
    deleted_task = row(db_session, StudyTask, auth[0], gone["client_uuid"])
    session = FocusSession(owner_id=auth[0], task_id=deleted_task.id, status="completed",
                           started_at=clock.now().replace(tzinfo=None), ended_at=clock.now().replace(tzinfo=None),
                           client_uuid=str(uuid4()))
    db_session.add(session)
    db_session.commit()
    assert focus.snapshot(db_session, session)["task"] is None
    assert summary.recent_sessions(actor, db_session)[0]["task_title"] is None
    db_session.rollback()
    # Candidate selection must choose the only live task, without clarification.
    result = runtime.run_agent(actor, db_session, "把保留任务推迟到明天", None, None)
    assert result["action"] is not None
    db_session.rollback()
    push(client, auth, {**live, "op_id": str(uuid4()), "action": "delete", "payload": {}},
         {**plan, "op_id": str(uuid4()), "action": "delete", "payload": {}})
    with pytest.raises(AppError) as exc:
        runtime.run_agent(actor, db_session, "把任务推迟到明天", None, None)
    assert exc.value.status_code == 422
    assert service.list_tasks(actor, db_session) == []
    db_session.rollback()
    today = client.get(API + "/today").json()
    assert today["plans"] == [] and today["summary"]["totals"]["active_plans"] == 0
    # A stored legacy task pointing at a soft-deleted plan has no plan title.
    legacy = StudyTask(owner_id=auth[0], title="旧引用", scheduled_date=clock.local_date(), plan_id=pid)
    db_session.add(legacy)
    db_session.commit()
    assert service.task_view(db_session, legacy)["plan_title"] is None
    assert service.list_tasks(actor, db_session)[0]["plan_title"] is None


def test_d4_soft_deleted_plan_all_http_plan_endpoints_404(client, auth):
    plan = op("study_plan", plan_data())
    pid = push(client, auth, plan)["results"][0]["server_id"]
    push(client, auth, {**plan, "op_id": str(uuid4()), "action": "delete", "payload": {}})
    for method, data in (("GET", None), ("PATCH", {"title": "改名", "expected_version": 2}),
                         ("DELETE", {"expected_version": 2})):
        response = client.request(method, API + f"/plans/{pid}", headers=auth[1], json=data)
        assert response.status_code == 404 and response.json()["code"] == "NOT_FOUND"


def test_d6_all_http_writers_and_idempotent_replays_do_not_waste_sequences(client, db_session, auth):
    prior = 0
    def advance():
        nonlocal prior
        pref = row(db_session, UserPreference, auth[0])
        assert pref.sync_seq == prior + 1
        prior = pref.sync_seq
    for index, key in enumerate((None, "m1c1-plan-key")):
        headers = {**auth[1], **({"X-Idempotency-Key": key} if key else {})}
        response = client.post(API + "/plans", headers=headers, json=plan_data(title=f"计划{index}"))
        assert response.status_code == 200, response.text
        advance()
        pid = response.json()["plan"]["id"]
        response = client.patch(API + f"/plans/{pid}", headers=auth[1], json={"expected_version": 1, "goal": "修改"})
        assert response.status_code == 200
        advance()
        response = client.post(API + "/tasks", headers=headers, json=task_data(plan_id=pid))
        assert response.status_code == 200, response.text
        advance()
        tid = response.json()["id"]
        response = client.patch(API + f"/tasks/{tid}", headers=headers, json={"expected_version": 1, "title": "编辑"})
        assert response.status_code == 200, response.text
        advance()
    for key in (None, "m1c1-focus-key"):
        headers = {**auth[1], **({"X-Idempotency-Key": key} if key else {})}
        response = client.post(API + "/focus/sessions", headers=headers, json={"duration_minutes": 25})
        assert response.status_code == 200, response.text
        advance()
        sid = response.json()["id"]
        for action, version in (("pause", 1), ("resume", 2), ("finish", 3)):
            response = client.post(API + f"/focus/sessions/{sid}/transition", headers=auth[1], json={"action": action, "expected_version": version})
            assert response.status_code == 200, response.text
            advance()
    response = client.post(API + "/checkins", headers=auth[1], json={"note": "当天"})
    assert response.status_code == 200
    advance()
    assert client.patch(API + "/settings/preferences", headers=auth[1], json={"theme_mode": "light"}).status_code == 200
    advance()
    pulled = pull(client)["items"]
    assert all(i["sync_seq"] > 0 and (i["client_uuid"] or i["entity"] == "user_preference") for i in pulled)
    assert pulled[-1]["sync_seq"] == prior


def test_d6_keyed_task_checkin_replay_and_agent_key_none_watermarks(client, db_session, auth):
    from app.agent import runtime
    actor = Actor(auth[0], "student", 0, "active", "x", "x", "", "")
    from app.study import service, checkins
    task = service.create_task(actor, db_session, task_data(), "synthetic-task-key")
    db_session.commit()
    assert service.create_task(actor, db_session, task_data(), "synthetic-task-key")["id"] == task["id"]
    db_session.commit()
    assert row(db_session, UserPreference, auth[0]).sync_seq == 1
    checkins.check_in(actor, db_session, "一次", False, "synthetic-checkin-key")
    db_session.commit()
    checkins.check_in(actor, db_session, "一次", False, "synthetic-checkin-key")
    db_session.commit()
    assert row(db_session, UserPreference, auth[0]).sync_seq == 2
    preview = runtime.run_agent(actor, db_session, "把离线任务推迟到明天", None, None)
    db_session.commit()
    action = preview["action"]
    runtime.confirm_action(actor, db_session, action["id"], action["preview_hash"], None)
    db_session.commit()
    assert row(db_session, StudyTask, auth[0]).sync_seq == 3


def test_d6_hard_delete_highest_business_sequence_does_not_reuse(client, db_session, auth):
    from sqlalchemy import delete
    a, b = op(), op()
    push(client, auth, a, b)
    db_session.execute(delete(StudyTask).where(StudyTask.client_uuid == b["client_uuid"]))
    db_session.commit()
    assert push(client, auth, op())["cursor"] == 3


def test_d7_existing_patch_move_kind_due_keeps_missing_fields_and_one_version(client, db_session, auth):
    a, b = op("study_plan", plan_data(title="一")), op("study_plan", plan_data(title="二"))
    task = op(payload=task_data(plan_client_uuid=a["client_uuid"], priority="high", estimated_minutes=40))
    result = push(client, auth, a, b, task)
    bid = result["results"][1]["server_id"]
    due = "2026-11-24T08:00:00+08:00"
    patch = {**task, "op_id": str(uuid4()), "base_version": 1,
             "payload": {"kind": "deadline", "due_at": due, "plan_client_uuid": b["client_uuid"]}}
    changed = push(client, auth, patch)
    stored = row(db_session, StudyTask, auth[0])
    assert (stored.plan_id, stored.kind, stored.priority, stored.estimated_minutes, stored.version, stored.sync_seq) == (bid, "deadline", "high", 40, 2, 4)
    assert stored.due_at.isoformat() == "2026-11-24T00:00:00"
    assert changed["cursor"] == 4
    # Partial focus edits preserve the omitted target and start timestamp.
    focus = op("focus_session", {"started_at": "2026-11-22T00:00:00Z", "target_minutes": 45, "status": "paused"})
    push(client, auth, focus)
    push(client, auth, {**focus, "op_id": str(uuid4()), "base_version": 1, "payload": {"accumulated_seconds": 10}})
    stored_focus = row(db_session, FocusSession, auth[0])
    assert stored_focus.target_minutes == 45 and stored_focus.status == "paused" and stored_focus.started_at.isoformat() == "2026-11-22T00:00:00"


def test_d7_archived_plan_blocks_all_upsert_paths_before_writes(client, db_session, auth):
    plan = op("study_plan", plan_data())
    task = op(payload=task_data(plan_client_uuid=plan["client_uuid"]))
    push(client, auth, plan, task)
    push(client, auth, {**plan, "op_id": str(uuid4()), "base_version": 1, "payload": {"status": "archived"}})
    for patch in ({"title": "字段"}, {"status": "done", "kind": "deadline"}, {"plan_client_uuid": None}):
        result = push(client, auth, {**task, "op_id": str(uuid4()), "base_version": 1, "payload": patch})
        assert result["results"][0]["code"] == "PLAN_ARCHIVED" and result["cursor"] is None
    assert row(db_session, StudyTask, auth[0]).version == 1


def test_d1_strict_payload_boundaries_intervals_and_preference_validation(client, auth):
    bad = [op(payload=task_data(estimated_minutes=True)), op(payload=task_data(scheduled_date="2026-99-01")),
           op(payload=task_data(planned_start_time="24:00")), op(payload=task_data(due_at="2026-11-23T00:00:00")),
           op("study_plan", plan_data(start_date="2026-11-25", end_date="2026-11-24")),
           op("daily_checkin", {"local_date": clock.local_date().isoformat(), "share_note": 1}),
           op("focus_session", {"started_at": "2026-11-22T00:00:00Z", "intervals": [{"start_at": "2026-11-22T00:00:00Z", "end_at": "2026-11-22T00:00:00Z"}]}),
           op("user_preference", {"gpa_scale": 4.0}), op("user_preference", {"pomodoro_minutes": True}),
           op("user_preference", {"sound_enabled": "false"})]
    result = push(client, auth, *bad)
    assert all(r["status"] == "rejected" for r in result["results"]) and result["cursor"] is None


def test_d3_lww_five_minute_cap_uses_server_time(client, db_session, auth):
    task = op()
    push(client, auth, task)
    stored = row(db_session, StudyTask, auth[0])
    stored.updated_at = clock.now().replace(tzinfo=None) + timedelta(minutes=6)
    db_session.commit()
    result = push(client, auth, {**task, "op_id": str(uuid4()), "base_version": 0,
                                "client_updated_at": "2099-01-01T00:00:00Z", "payload": {"title": "不应赢"}})
    assert result["results"][0]["status"] == "conflict_server_won" and result["cursor"] is None


def test_d5_seed_four_entities_have_uuid_and_null_legacy_stays_null(client, db_session):
    from tests.owner_support import login_headers
    headers = login_headers(client)
    owner = client.app.state.binding.owner_id
    synthetic_auth = (owner, headers)
    push(client, synthetic_auth, op('study_plan', plan_data()), op(),
         op('focus_session', {'started_at': '2026-11-22T00:00:00Z', 'status': 'completed'}),
         op('daily_checkin', {'local_date': clock.local_date().isoformat()}))
    for model in (StudyPlan, StudyTask, FocusSession, DailyCheckin):
        db_session.expire_all()
        rows = db_session.scalars(select(model)).all()
        assert rows and all(item.client_uuid for item in rows)


def test_d1_sync_authentication_and_student_boundary(client, db_session):
    assert client.get(API + "/sync/pull").status_code == 401
    assert client.post(API + "/sync/push", json={"ops": [op()]}).status_code == 401
    user = User(username="m1c1_admin", password_hash=hash_password(PASSWORD), role="admin", status="active", display_name="管理员", department="", grade="", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(user)
    db_session.commit()
    response = __import__('tests.owner_support', fromlist=['launch_response']).launch_response(client, user.username)
    assert response.status_code == 200
    headers = {"Origin": "http://127.0.0.1:8000", "X-CSRF-Token": response.json()["csrf_token"]}
    assert client.get(API + "/sync/pull").status_code == 200
    assert client.post(API + "/sync/push", headers=headers, json={"ops": [op()]}).status_code == 200


def test_d4_agent_pending_reschedule_rejects_soft_deleted_task(client, db_session, auth):
    from app.agent import runtime
    from app.core.errors import AppError
    from app.db.models import AgentAction
    actor = Actor(auth[0], "student", 0, "active", "x", "x", "", "")
    task = op()
    push(client, auth, task)
    action = runtime.run_agent(actor, db_session, "把离线任务推迟到明天", None, None)["action"]
    db_session.commit()
    push(client, auth, {**task, "op_id": str(uuid4()), "action": "delete", "payload": {}})
    with pytest.raises(AppError) as exc:
        runtime.confirm_action(actor, db_session, action["id"], action["preview_hash"], None)
    assert exc.value.status_code == 404
    db_session.rollback()
    assert db_session.get(AgentAction, action["id"]).status == "pending"


def test_d7_completion_fields_on_reopen_and_plan_movement_apply_once(client, db_session, auth):
    a, b = op("study_plan", plan_data(title="原计划")), op("study_plan", plan_data(title="目标计划"))
    task = op(payload=task_data(status="done", plan_client_uuid=a["client_uuid"]))
    created = push(client, auth, a, b, task)
    bid = created["results"][1]["server_id"]
    patch = {**task, "op_id": str(uuid4()), "base_version": 1, "payload": {
        "status": "todo", "title": "新标题", "scheduled_date": (clock.local_date() + timedelta(days=1)).isoformat(),
        "planned_start_time": "09:15", "estimated_minutes": 45, "priority": "high", "kind": "deadline",
        "due_at": "2026-11-25T08:00:00+08:00", "plan_client_uuid": b["client_uuid"]}}
    changed = push(client, auth, patch)
    task_row = row(db_session, StudyTask, auth[0])
    assert task_row.title == "新标题" and task_row.status == "todo" and task_row.plan_id == bid
    assert task_row.scheduled_date == clock.local_date() + timedelta(days=1)
    assert task_row.planned_start_time.isoformat() == "09:15:00" and task_row.estimated_minutes == 45
    assert task_row.priority == "high" and task_row.kind == "deadline" and task_row.due_at.isoformat() == "2026-11-25T00:00:00"
    assert (task_row.version, task_row.sync_seq, task_row.completed_at) == (2, 4, None)
    assert changed["cursor"] == 4
    assert [event.kind for event in db_session.scalars(select(TaskEvent).order_by(TaskEvent.id))] == ["completed", "reopened"]


def test_d1_mixed_batch_rejection_keeps_other_writes_and_legal_defaults(client, db_session, auth):
    plan = op("study_plan", plan_data())
    task = op()
    check = op("daily_checkin", {"local_date": clock.local_date().isoformat()})
    result = push(client, auth, plan, op(payload={"deleted_at": "forbidden"}), task, check)
    assert [r["status"] for r in result["results"]] == ["created", "rejected", "created", "created"]
    assert result["cursor"] == 3 and result["next_entity"] == "daily_checkin"
    p, t, c = row(db_session, StudyPlan, auth[0]), row(db_session, StudyTask, auth[0]), row(db_session, DailyCheckin, auth[0])
    assert (p.goal, p.daily_minutes, p.status) == ("", 60, "active")
    assert (t.estimated_minutes, t.priority, t.status, t.kind) == (25, "normal", "todo", "task")
    assert c.note == "" and c.share_note is False


def test_d6_guard_and_allocator_preserve_caller_pending_writes(client, db_session, auth):
    from app.db.models import AuditLog
    from app.study.service import _next_sync_seq, _sync_write_guard
    marker = AuditLog(actor_id=auth[0], action="synthetic.pending", target_type="user", target_id=auth[0])
    db_session.add(marker)
    _sync_write_guard(db_session, auth[0])
    _sync_write_guard(db_session, auth[0])
    assert _next_sync_seq(db_session, auth[0], 0) == []
    assert db_session.scalar(select(UserPreference).where(UserPreference.user_id == auth[0])) is None
    assert _next_sync_seq(db_session, auth[0], 2) == [1, 2]
    db_session.commit()
    assert db_session.get(AuditLog, marker.id).action == "synthetic.pending"
