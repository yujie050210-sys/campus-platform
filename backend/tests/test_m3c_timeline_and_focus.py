"""M3-C real REST/sync regressions; all users, dates and intervals are synthetic."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from tests.owner_support import Actor
from app.auth.service import hash_password
from app.core.clock import clock, iso
from app.db.models import FocusInterval, FocusSession, StudyTask, User
from app.study import focus

API = "/api/v1"
T0 = datetime(2026, 11, 29, 16, 0, tzinfo=timezone.utc)


@pytest.fixture
def ctx(client, db_session, monkeypatch):
    moment = [T0]
    monkeypatch.setattr(clock, "now", lambda: moment[0])
    user = User(username="m3c_synthetic", password_hash=hash_password("m3c-synthetic-password"),
                role="student", status="active", display_name="合成测试", department="", grade="", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(user)
    db_session.commit()
    uid = user.id
    response = __import__('tests.owner_support', fromlist=['launch_response']).launch_response(client, user.username)
    assert response.status_code == 200, response.text
    headers = {"Origin": "http://127.0.0.1:8000", "X-CSRF-Token": response.json()["csrf_token"]}
    db_session.rollback()
    return uid, headers, moment


def post(client, ctx, path, data, **kwargs):
    return client.post(API + path, headers={**ctx[1], **kwargs.pop("headers", {})}, json=data, **kwargs)


def wire(payload, **extra):
    return {"op_id": str(uuid4()), "client_uuid": str(uuid4()), "entity": "focus_session",
            "action": "upsert", "payload": payload, **extra}


def push(client, ctx, operation):
    response = post(client, ctx, "/sync/push", {"ops": [operation]})
    assert response.status_code == 200, response.text
    return response.json()["results"][0]


def interval(start, end):
    return {"start_at": iso(start), "end_at": iso(end)}


def test_deadline_local_midnight_derivation_and_patch_validation(client, ctx):
    response = post(client, ctx, "/tasks", {"title": "DDL", "kind": "deadline", "due_at": "2026-12-01T00:15:00"})
    assert response.status_code == 200, response.text
    task = response.json()
    assert (task["kind"], task["scheduled_date"], task["due_at"]) == ("deadline", "2026-12-01", "2026-11-30T16:15:00Z")
    for payload in ({"kind": "deadline"}, {"kind": "invalid"}, {"kind": "deadline", "due_at": "bad"}):
        assert post(client, ctx, "/tasks", {"title": "非法", **payload}).status_code == 422
    changed = client.patch(API + f"/tasks/{task['id']}", headers=ctx[1], json={"expected_version": 1, "due_at": None})
    assert changed.status_code == 422


def test_today_deadline_half_open_window_and_backlog_order(client, db_session, ctx):
    uid = ctx[0]
    # Business today is 2026-11-30; UTC lower/upper bounds are Nov22/Dec7 16:00.
    for index, due in enumerate((datetime(2026, 11, 22, 15, 59, 59), datetime(2026, 11, 22, 16),
                                 datetime(2026, 12, 7, 15, 59, 59), datetime(2026, 12, 7, 16))):
        db_session.add(StudyTask(owner_id=uid, title=str(index), kind="deadline", due_at=due,
                                 scheduled_date=datetime(2026, 11, 30).date()))
    db_session.add(StudyTask(owner_id=uid, title="历史", scheduled_date=datetime(2026, 11, 1).date()))
    db_session.commit()
    today = client.get(API + "/today").json()
    assert [t["title"] for t in today["deadlines"]] == ["1", "2"]
    week = client.get(API + "/tasks?start=2026-11-30&end=2026-12-06").json()
    assert [t["title"] for t in week["backlog"]] == ["历史", "0", "1", "2", "3"]
    assert len({t["id"] for t in week["backlog"]}) == 5


def test_plan_children_accept_deadline_and_real_start(client, ctx):
    response = post(client, ctx, "/plans", {"title": "按天", "start_date": "2026-11-30", "end_date": "2026-12-01", "tasks": [
        {"title": "提交", "kind": "deadline", "due_at": "2026-12-01T00:00:00+08:00", "planned_start_time": "10:15"}]})
    assert response.status_code == 200, response.text
    child = response.json()["tasks"][0]
    assert (child["scheduled_date"], child["kind"], child["planned_start_time"]) == ("2026-12-01", "deadline", "10:15:00")


@pytest.mark.parametrize("minutes", [1, 17, 90, 120, 180])
def test_custom_focus_and_uuid(client, ctx, minutes):
    response = post(client, ctx, "/focus/sessions", {"duration_minutes": minutes})
    assert response.status_code == 200, response.text
    assert response.json()["target_minutes"] == minutes
    assert response.json()["client_uuid"]


@pytest.mark.parametrize("minutes", [0, 181, True, 1.5, "25"])
def test_custom_focus_rejects_non_integer_or_range(client, ctx, minutes):
    assert post(client, ctx, "/focus/sessions", {"duration_minutes": minutes}).status_code == 422


@pytest.mark.parametrize("minutes", [90, 120])
def test_dynamic_stale_strict_boundary(db_session, ctx, minutes):
    actor = Actor(ctx[0], "student", 0, "active", "x", "x", "", "")
    view = focus.start_focus(actor, db_session, minutes, None, None)
    db_session.commit()
    row = db_session.get(FocusSession, view["id"])
    ctx[2][0] = T0 + timedelta(minutes=minutes)
    assert focus._is_stale(row, ctx[2][0].replace(tzinfo=None)) is False
    ctx[2][0] += timedelta(seconds=1)
    settled = focus.current_focus(actor, db_session)
    assert (settled["status"], settled["accumulated_seconds"], settled["stale_minutes"]) == ("completed", minutes * 60, minutes)


def test_manual_atomic_idempotence_future_overlap_and_task_ownership(client, db_session, ctx):
    payload = {"ended_at": iso(T0 - timedelta(hours=1)), "duration_minutes": 17}
    headers = {"X-Idempotency-Key": "m3c-manual"}
    first = post(client, ctx, "/focus/sessions/manual", payload, headers=headers)
    assert first.status_code == 200, first.text
    again = post(client, ctx, "/focus/sessions/manual", payload, headers=headers)
    assert again.json()["id"] == first.json()["id"]
    assert first.json()["accumulated_seconds"] == 1020
    assert len(db_session.scalars(select(FocusInterval)).all()) == 1
    db_session.rollback()
    overlap = post(client, ctx, "/focus/sessions/manual", payload)
    assert (overlap.status_code, overlap.json()["code"]) == (409, "FOCUS_INTERVAL_OVERLAP")
    assert post(client, ctx, "/focus/sessions/manual", {**payload, "ended_at": iso(T0 + timedelta(seconds=61))}).status_code == 422
    assert post(client, ctx, "/focus/sessions/manual", {**payload, "ended_at": iso(T0), "task_id": 99999}).status_code == 404


def test_sync_running_start_pull_rest_pause_resume_and_refresh_continuity(client, ctx):
    start = T0 - timedelta(minutes=20)
    operation = wire({"started_at": iso(start), "last_resumed_at": iso(start), "target_minutes": 90,
                      "status": "running", "accumulated_seconds": 0})
    assert push(client, ctx, operation)["status"] == "created"
    pulled = client.get(API + "/sync/pull").json()["items"][0]["payload"]
    assert pulled["last_resumed_at"] == iso(start)
    assert pulled["intervals"] == [interval(start, start)]
    current = client.get(API + "/focus/sessions/current").json()["session"]
    assert current["accumulated_seconds"] == 1200
    ctx[2][0] += timedelta(seconds=5)
    assert client.get(API + "/focus/sessions/current").json()["session"]["accumulated_seconds"] == 1205
    end = ctx[2][0] + timedelta(seconds=10)
    ctx[2][0] = end
    update = {**operation, "op_id": str(uuid4()), "base_version": 1, "payload": {
        "status": "paused", "last_resumed_at": None, "accumulated_seconds": 1215,
        "intervals": [interval(start, T0 + timedelta(seconds=5)), interval(T0 + timedelta(seconds=5), end)]}}
    assert push(client, ctx, update)["status"] == "applied"
    ctx[2][0] += timedelta(minutes=5)
    resumed = ctx[2][0]
    update.update(op_id=str(uuid4()), base_version=2, payload={"status": "running", "last_resumed_at": iso(resumed)})
    assert push(client, ctx, update)["status"] == "applied"
    ctx[2][0] += timedelta(seconds=10)
    view = client.get(API + "/focus/sessions/current").json()["session"]
    assert view["accumulated_seconds"] == 1225
    response = post(client, ctx, f"/focus/sessions/{view['id']}/transition", {"action": "pause", "expected_version": 3})
    assert response.json()["accumulated_seconds"] == 1225


@pytest.mark.parametrize("mode", ["prefix", "suffix", "both", "empty", "omitted"])
def test_sync_non_destructive_closed_ledger(client, ctx, mode):
    start = T0 - timedelta(hours=2)
    old = [interval(start, start + timedelta(seconds=10)), interval(start + timedelta(seconds=30), start + timedelta(seconds=40))]
    operation = wire({"started_at": iso(start), "ended_at": iso(start + timedelta(seconds=50)),
                      "status": "paused", "accumulated_seconds": 20, "intervals": old})
    assert push(client, ctx, operation)["status"] == "created"
    spans = {"prefix": [interval(start + timedelta(seconds=50), start + timedelta(seconds=60))],
             "suffix": [interval(start - timedelta(seconds=20), start - timedelta(seconds=10))],
             "both": [interval(start + timedelta(seconds=15), start + timedelta(seconds=25))], "empty": []}
    payload = {"accumulated_seconds": 20 if mode in {"empty", "omitted"} else 30}
    if mode != "omitted":
        payload["intervals"] = spans[mode]
    result = push(client, ctx, {**operation, "op_id": str(uuid4()), "base_version": 1, "payload": payload})
    assert result["status"] == "applied", result
    pulled = client.get(API + "/sync/pull").json()["items"][0]["payload"]
    assert all(item in pulled["intervals"] for item in old)


def test_sync_prefix_shorter_accumulated_cannot_delete_history(client, ctx):
    start = T0 - timedelta(hours=1)
    operation = wire({"started_at": iso(start), "status": "paused", "accumulated_seconds": 600,
                      "intervals": [interval(start, start + timedelta(minutes=10))]})
    assert push(client, ctx, operation)["status"] == "created"
    result = push(client, ctx, {**operation, "op_id": str(uuid4()), "base_version": 1, "payload": {
        "accumulated_seconds": 300, "intervals": [interval(start + timedelta(minutes=15), start + timedelta(minutes=20))]}})
    assert result["status"] == "rejected"


def test_sync_microseconds_restored_and_subsecond_preserved(client, ctx):
    start = T0 - timedelta(hours=1)
    precise = start + timedelta(microseconds=900)
    operation = wire({"started_at": iso(start), "status": "paused", "accumulated_seconds": 9,
                      "intervals": [interval(precise, start + timedelta(seconds=10))]})
    assert push(client, ctx, operation)["status"] == "created"
    assert push(client, ctx, {**operation, "op_id": str(uuid4()), "base_version": 1, "payload": {
        "intervals": [interval(start, start + timedelta(seconds=10))]}})["status"] == "applied"
    pulled = client.get(API + "/sync/pull").json()["items"][0]["payload"]
    assert pulled["intervals"][0]["start_at"] == iso(precise)
    tiny = wire({"started_at": iso(T0), "status": "paused", "accumulated_seconds": 0,
                 "intervals": [interval(T0, T0 + timedelta(milliseconds=1))]})
    assert push(client, ctx, tiny)["status"] == "created"


@pytest.mark.parametrize("variant", ["future", "overcap", "forged", "ceil", "self_overlap", "nonrunning_active", "bad_target"])
def test_direct_sync_focus_hard_safety_rejections(client, ctx, variant):
    start = T0 - timedelta(minutes=10)
    data = {"started_at": iso(start), "ended_at": iso(T0), "target_minutes": 25, "status": "paused",
            "accumulated_seconds": 10, "intervals": [interval(start, start + timedelta(seconds=10))]}
    if variant == "future":
        data["ended_at"] = iso(T0 + timedelta(seconds=61))
    elif variant == "overcap":
        data["accumulated_seconds"] = 1501
    elif variant == "forged":
        data["accumulated_seconds"] = 11
    elif variant == "ceil":
        data.update(accumulated_seconds=4, intervals=[interval(start, start + timedelta(seconds=1.001)),
                     interval(start + timedelta(seconds=2), start + timedelta(seconds=3.001))])
    elif variant == "self_overlap":
        data["intervals"].append(interval(start, start + timedelta(seconds=1)))
    elif variant == "nonrunning_active":
        data["last_resumed_at"] = iso(T0)
    else:
        data["target_minutes"] = True
    result = push(client, ctx, wire(data))
    assert result["status"] == "rejected", result


def test_sync_resume_requires_active_start_and_cross_session_overlap_rejected(client, ctx):
    start = T0 - timedelta(hours=1)
    operation = wire({"started_at": iso(start), "status": "paused", "accumulated_seconds": 10,
                      "intervals": [interval(start, start + timedelta(seconds=10))]})
    assert push(client, ctx, operation)["status"] == "created"
    assert push(client, ctx, {**operation, "op_id": str(uuid4()), "base_version": 1,
                             "payload": {"status": "running"}})["status"] == "rejected"
    result = push(client, ctx, wire(operation["payload"]))
    assert (result["status"], result["code"]) == ("rejected", "FOCUS_INTERVAL_OVERLAP")


@pytest.mark.parametrize("include", [True, False])
def test_sync_historical_stale_double_freeze(client, db_session, ctx, include):
    start = (T0 - timedelta(hours=3)).replace(tzinfo=None)
    session = FocusSession(owner_id=ctx[0], client_uuid=str(uuid4()), target_minutes=25,
                           status="completed", started_at=start, ended_at=start + timedelta(hours=1),
                           accumulated_seconds=1500, version=1)
    db_session.add(session)
    db_session.flush()
    db_session.add(FocusInterval(owner_id=ctx[0], session_id=session.id, start_at=start, end_at=start + timedelta(hours=1)))
    db_session.commit()
    operation = wire({}, client_uuid=session.client_uuid, base_version=1)
    db_session.rollback()
    if include:
        operation["payload"]["intervals"] = [interval(start, start + timedelta(hours=1))]
    assert push(client, ctx, operation)["status"] == "applied"
    result = push(client, ctx, {**operation, "op_id": str(uuid4()), "base_version": 2,
                               "payload": {**operation["payload"], "accumulated_seconds": 0}})
    assert result["status"] == "rejected"


def test_sync_explicit_tail_placeholder_and_legacy_server_generated_placeholder(client, ctx):
    start = T0 - timedelta(minutes=1)
    explicit = wire({'started_at': iso(start), 'status': 'running', 'intervals': [interval(start, start)]})
    assert push(client, ctx, explicit)['status'] == 'created'
    data = client.get(API + '/sync/pull').json()['items'][0]['payload']
    assert data['last_resumed_at'] == iso(start) and data['intervals'] == [interval(start, start)]
    # An untyped zero-only ledger cannot express whether it is open or terminal.
    ambiguous = wire({'started_at': iso(T0), 'intervals': [interval(T0, T0)]})
    assert push(client, ctx, ambiguous)['status'] == 'rejected'
    fallback = wire({'started_at': iso(T0)})
    assert push(client, ctx, fallback)['status'] == 'created'
    payload = next(item['payload'] for item in client.get(API + '/sync/pull').json()['items']
                   if item['client_uuid'] == fallback['client_uuid'])
    assert payload['intervals'] == [interval(T0, T0)]


def test_sync_stale_interval_edit_cannot_bypass_double_freeze(client, db_session, ctx):
    start = (T0 - timedelta(hours=3)).replace(tzinfo=None)
    session = FocusSession(owner_id=ctx[0], client_uuid=str(uuid4()), target_minutes=25,
                           status='completed', started_at=start, ended_at=start + timedelta(hours=1),
                           accumulated_seconds=1500, version=1)
    db_session.add(session)
    db_session.flush()
    db_session.add(FocusInterval(owner_id=ctx[0], session_id=session.id, start_at=start, end_at=start + timedelta(hours=1)))
    db_session.commit()
    operation = wire({'intervals': [interval(start, start + timedelta(minutes=25))]}, client_uuid=session.client_uuid, base_version=1)
    db_session.rollback()
    assert push(client, ctx, operation)['status'] == 'rejected'


def test_sync_partial_overlapping_replacement_cannot_erase_ledger_edges(client, ctx):
    start = T0 - timedelta(minutes=10)
    operation = wire({'started_at': iso(start), 'status': 'paused', 'accumulated_seconds': 60,
                      'intervals': [interval(start, start + timedelta(seconds=60))]})
    assert push(client, ctx, operation)['status'] == 'created'
    result = push(client, ctx, {**operation, 'op_id': str(uuid4()), 'base_version': 1, 'payload': {
        'accumulated_seconds': 10, 'intervals': [interval(start+timedelta(seconds=10), start+timedelta(seconds=20))]}})
    assert result['status'] == 'rejected'


def test_timeline_manual_and_sync_are_student_scoped(client, db_session, ctx):
    other = User(username='m3c_other', password_hash=hash_password('m3c-other-password'),
                 role='student', status='active', display_name='合成乙', department='', grade='', school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(other)
    db_session.flush()
    task = StudyTask(owner_id=other.id, title='他人DDL', kind='deadline', due_at=T0.replace(tzinfo=None),
                     scheduled_date=T0.date())
    db_session.add(task)
    db_session.commit()
    tid = task.id
    db_session.rollback()
    assert client.get(API+'/today').json()['deadlines'] == []
    assert client.get(API+'/tasks?start=2026-11-29&end=2026-12-05').json()['backlog'] == []
    assert client.patch(API+f'/tasks/{tid}', headers=ctx[1], json={'expected_version': 1, 'title': '不能改'}).status_code == 404
    assert post(client, ctx, '/focus/sessions/manual', {'ended_at': iso(T0), 'duration_minutes': 1, 'task_id': tid}).status_code == 404
    db_session.expire_all()
    other.role = 'admin'
    db_session.commit()
    response = __import__('tests.owner_support', fromlist=['launch_response']).launch_response(client, other.username)
    admin_headers = {'Origin': 'http://127.0.0.1:8000', 'X-CSRF-Token': response.json()['csrf_token']}
    assert client.get(API+'/today').status_code == 200
    assert client.get(API+'/tasks?start=2026-11-29&end=2026-12-05').status_code == 200
    assert client.post(API+'/focus/sessions/manual', headers=admin_headers,
                       json={'ended_at': iso(T0), 'duration_minutes': 1}).status_code == 200


@pytest.mark.parametrize('minutes', [0, 181, True, 1.5, '17'])
def test_manual_rejects_duration_and_naive_time(client, ctx, minutes):
    assert post(client, ctx, '/focus/sessions/manual', {'duration_minutes': minutes, 'ended_at': iso(T0)}).status_code == 422
    assert post(client, ctx, '/focus/sessions/manual', {'duration_minutes': 1, 'ended_at': '2026-11-29T12:00:00'}).status_code == 422


def test_manual_future_tolerance_and_adjacent_intervals(client, ctx):
    first = post(client, ctx, '/focus/sessions/manual', {'duration_minutes': 1, 'ended_at': iso(T0)})
    assert first.status_code == 200
    adjacent = post(client, ctx, '/focus/sessions/manual', {'duration_minutes': 1, 'ended_at': iso(T0+timedelta(seconds=60))})
    assert adjacent.status_code == 200, adjacent.text
