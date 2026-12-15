"""B13-1b HTTP contracts using private synthetic users, sources and ledgers."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.auth.service import actor_from, hash_password
from app.core.clock import FixedClock
from app.db import models
from app.knowledge.sources import build_source_ref, unlinked_source_ref

API = "/api/v1"
ORIGIN = "http://testserver"
PASSWORD = "b131b-synthetic-password"
SCHOOL_KEYS = {
    "id", "school_name", "major_name", "exam_subject", "retest_line",
    "admission_ratio", "status", "reason_code", "source_ref",
}
REF_KEYS = {
    "source_kind", "source_id", "label", "scope", "publisher", "source_url",
    "file_name", "file_sha256", "captured_at", "effective_at", "expires_at",
    "usable", "availability_status", "block_reason",
}
TARGET_DEFAULTS = {"kaoyan": {}, "competition": {}, "cert": {}}


def _user(db, name, role="student"):
    user = models.User(
        username=name, password_hash=hash_password(PASSWORD), role=role,
        display_name="Synthetic track actor", department="Synthetic department",
        grade="2026", status="active",
    )
    db.add(user)
    db.commit()
    return user


def _login(client, user):
    response = client.post(
        f"{API}/auth/login", json={"username": user.username, "password": PASSWORD},
        headers={"Origin": ORIGIN},
    )
    assert response.status_code == 200, response.text
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


def _actor(db, user):
    session = db.scalar(select(models.UserSession).where(models.UserSession.user_id == user.id))
    assert session is not None
    return actor_from(user, session)


def _source(db, name="Campus synthetic source", scope="campus", status="published", owner_id=None):
    document = models.Document(title=name, scope=scope, owner_id=owner_id, status="active",
                               school_id=3442 if scope == "campus" else None)
    db.add(document)
    db.flush()
    version = models.DocumentVersion(
        document_id=document.id, version_no=1, status=status,
        file_name=f"{name}.txt", file_hash="b131b-" + name,
        publisher="Synthetic publisher",
    )
    db.add(version)
    db.commit()
    return version


def _rule(db, source_id, school="Synthetic school", major="Synthetic major", **values):
    row = models.TrackSchoolRule(
        school_name=school, major_name=major, exam_subject=values.pop("exam_subject", "Math"),
        retest_line=values.pop("retest_line", 350), admission_ratio=values.pop("admission_ratio", "1:8"),
        source_version_id=source_id, **values,
    )
    db.add(row)
    db.commit()
    return row


def _draft(source_id, school="Synthetic school", major="Synthetic major", **values):
    return {
        "school_name": school, "major_name": major, "exam_subject": "Math",
        "retest_line": 350, "admission_ratio": "1:8", "source_version_id": source_id,
        **values,
    }


def _schools(client, headers):
    response = client.get(f"{API}/tracks/schools", headers=headers)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"items"}
    return response.json()["items"]


def _school_snapshot(db):
    db.expire_all()
    count = db.scalar(select(func.count()).select_from(models.TrackSchoolRule))
    rows = db.execute(select(
        models.TrackSchoolRule.id, models.TrackSchoolRule.school_name,
        models.TrackSchoolRule.major_name, models.TrackSchoolRule.exam_subject,
        models.TrackSchoolRule.retest_line, models.TrackSchoolRule.admission_ratio,
        models.TrackSchoolRule.source_version_id, models.TrackSchoolRule.updated_at,
    ).order_by(models.TrackSchoolRule.id)).all()
    return count, [tuple(row) for row in rows]


def _target_snapshot(db):
    db.expire_all()
    count = db.scalar(select(func.count()).select_from(models.TrackTarget))
    rows = db.execute(select(
        models.TrackTarget.id, models.TrackTarget.user_id, models.TrackTarget.track_kind,
        models.TrackTarget.target_json, models.TrackTarget.updated_at,
    ).order_by(models.TrackTarget.id)).all()
    return count, [tuple(row) for row in rows]


def _error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["code"] == code


def _fixed(monkeypatch):
    from app.study import checkins
    from app.tracks import routes as tracks_routes, service as tracks_service

    fixed = FixedClock(datetime(2026, 2, 18, 4, 0, tzinfo=timezone.utc))
    monkeypatch.setattr(tracks_service, "clock", fixed)
    monkeypatch.setattr(tracks_routes, "clock", fixed)
    monkeypatch.setattr(checkins, "clock", fixed)
    return fixed


def _task(db, owner_id, today, status="todo", title="Synthetic task"):
    row = models.StudyTask(owner_id=owner_id, title=title, scheduled_date=today, status=status)
    db.add(row)
    db.flush()
    return row


def _overview(client, headers):
    response = client.get(f"{API}/tracks/overview", headers=headers)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"done", "total", "progress", "heat", "streak"}
    return response.json()


def test_01_five_endpoints_reachable_and_auth_matrix(client, db_session):
    endpoints = [
        ("GET", "/tracks/schools", None), ("GET", "/tracks/targets", None),
        ("PUT", "/tracks/targets/cert", {}), ("GET", "/tracks/overview", None),
        ("PUT", "/admin/tracks/schools", {"items": []}),
    ]
    for method, path, body in endpoints:
        _error(client.request(method, API + path, json=body, headers={"Origin": ORIGIN}), 401, "UNAUTHORIZED")
    student = _user(db_session, "tracks_auth_student")
    admin = _user(db_session, "tracks_auth_admin", "admin")
    headers = _login(client, student)
    for method, path, body in endpoints[:4]:
        response = client.request(method, API + path, json=body, headers=headers)
        assert response.status_code == 200, response.text
    _error(client.put(API + endpoints[4][1], json={"items": []}, headers=headers), 403, "FORBIDDEN")
    for token in (None, "wrong-token"):
        bad_headers = {"Origin": ORIGIN}
        if token:
            bad_headers["X-CSRF-Token"] = token
        _error(client.put(f"{API}/tracks/targets/cert", json={}, headers=bad_headers), 403, "CSRF_INVALID")
    headers = _login(client, admin)
    for method, path, body in endpoints[:4]:
        _error(client.request(method, API + path, json=body, headers=headers), 403, "FORBIDDEN")
    assert client.put(f"{API}/admin/tracks/schools", json={"items": []}, headers=headers).status_code == 200
    _error(client.put(f"{API}/admin/tracks/schools", json={"items": []}, headers={"Origin": ORIGIN}), 403, "CSRF_INVALID")
    _error(client.get(f"{API}/tracks/schools", headers={**headers, "Origin": "https://untrusted.invalid"}), 403, "ORIGIN_REJECTED")


def test_02_schools_item_nine_keys_and_source_ref_fourteen_keys(client, db_session):
    actor = _user(db_session, "tracks_shapes")
    source = _source(db_session)
    first = _rule(db_session, source.id)
    second = _rule(db_session, source.id)
    blocked = _source(db_session, "Blocked campus", status="withdrawn")
    third = _rule(db_session, blocked.id, school="Blocked school")
    items = _schools(client, _login(client, actor))
    assert [item["id"] for item in items] == [first.id, second.id, third.id]
    assert len(items) == 3
    for item in items:
        assert set(item) == SCHOOL_KEYS
        assert isinstance(item["source_ref"], dict)
        assert set(item["source_ref"]) == REF_KEYS
    assert items[-1]["reason_code"] == "source_blocked"


def test_03_schools_source_missing_branch(client, db_session):
    actor = _user(db_session, "tracks_missing")
    with closing(sqlite3.connect(db_session.get_bind().url.database)) as raw:
        raw.execute("PRAGMA foreign_keys=OFF")
        raw.execute(
            "INSERT INTO track_school_rule (school_name,major_name,exam_subject,retest_line,"
            "admission_ratio,source_version_id,updated_at) VALUES ('Missing school','Major','',350,'1:8',999999,'2026-01-01')"
        )
        raw.commit()
    item = _schools(client, _login(client, actor))[0]
    assert (item["status"], item["reason_code"]) == ("unknown", "source_missing")
    assert item["retest_line"] is None and item["admission_ratio"] is None
    assert item["source_ref"] == unlinked_source_ref()


def test_04_schools_campus_blocked_branch_masks_both_numbers(client, db_session):
    user = _user(db_session, "tracks_blocked")
    source = _source(db_session, status="withdrawn")
    _rule(db_session, source.id)
    headers = _login(client, user)
    expected = build_source_ref(_actor(db_session, user), db_session, "knowledge_version", source.id)
    assert expected["usable"] is False
    assert expected["block_reason"] == "source_withdrawn"
    item = _schools(client, headers)[0]
    assert (item["status"], item["reason_code"]) == ("unknown", "source_blocked")
    assert item["retest_line"] is None and item["admission_ratio"] is None
    assert item["source_ref"] == expected


def test_05_schools_non_campus_scope_degrades_to_unlinked_ref(client, db_session):
    user = _user(db_session, "tracks_personal")
    secrets = []
    for status in ("ready", "draft"):
        source = _source(db_session, f"Private-{status}-SECRET", "personal", status, user.id)
        secrets.extend([f"Private-{status}-SECRET", source.file_name, source.file_hash])
        _rule(db_session, source.id, school=f"Public label {status}")
    headers = _login(client, user)
    response = client.get(f"{API}/tracks/schools", headers=headers)
    assert response.status_code == 200, response.text
    assert len(response.json()["items"]) == 2
    for item in response.json()["items"]:
        assert (item["status"], item["reason_code"]) == ("unknown", "source_blocked")
        assert item["retest_line"] is None and item["admission_ratio"] is None
        assert item["source_ref"] == unlinked_source_ref()
    for secret in secrets:
        assert secret not in response.text


def test_06_schools_field_unpublished_keeps_filled_field_both_directions(client, db_session):
    user = _user(db_session, "tracks_unpublished")
    source = _source(db_session)
    _rule(db_session, source.id, school="Line only", admission_ratio=None)
    _rule(db_session, source.id, school="Ratio only", retest_line=None)
    _rule(db_session, source.id, school="Blank ratio", admission_ratio="   ")
    items = _schools(client, _login(client, user))
    assert [(item["retest_line"], item["admission_ratio"]) for item in items] == [(350, None), (None, "1:8"), (350, None)]
    assert all((item["status"], item["reason_code"]) == ("unknown", "field_unpublished") for item in items)


def test_07_schools_known_branch(client, db_session):
    user = _user(db_session, "tracks_known")
    source = _source(db_session)
    row = _rule(db_session, source.id)
    item = _schools(client, _login(client, user))[0]
    assert item["id"] == row.id
    assert (item["status"], item["reason_code"], item["retest_line"], item["admission_ratio"]) == ("known", None, 350, "1:8")
    assert item["source_ref"]["usable"] is True


def test_08_admin_replace_insert_update_delete_and_empty_clears(client, db_session):
    admin = _user(db_session, "tracks_replace", "admin")
    source = _source(db_session)
    headers = _login(client, admin)
    audit_count = db_session.scalar(select(func.count()).select_from(models.AuditLog))
    response = client.put(f"{API}/admin/tracks/schools", headers=headers, json={"items": [_draft(source.id, "School A"), _draft(source.id, "School B")]})
    assert response.status_code == 200, response.text
    first, second = response.json()["items"]
    assert first["id"] < second["id"]
    payload = {"items": [_draft(source.id, "School B", retest_line=380), _draft(source.id, " School A ", exam_subject=" English ")]}
    response = client.put(f"{API}/admin/tracks/schools", headers=headers, json=payload)
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["id"] for item in items] == [first["id"], second["id"]]
    assert [item["school_name"] for item in items] == ["School A", "School B"]
    assert items[0]["exam_subject"] == "English" and items[1]["retest_line"] == 380
    assert all(set(item) == SCHOOL_KEYS and set(item["source_ref"]) == REF_KEYS for item in items)
    response = client.put(f"{API}/admin/tracks/schools", headers=headers, json={"items": [_draft(source.id, "School B")]})
    assert response.status_code == 200, response.text
    assert [item["id"] for item in response.json()["items"]] == [second["id"]]
    assert _school_snapshot(db_session)[0] == 1
    response = client.put(f"{API}/admin/tracks/schools", headers=headers, json={"items": []})
    assert response.status_code == 200 and response.json() == {"items": []}
    assert _school_snapshot(db_session) == (0, [])
    assert db_session.scalar(select(func.count()).select_from(models.AuditLog)) == audit_count


def test_09_admin_rejects_bad_fields_and_unusable_sources_with_zero_writes(client, db_session):
    admin = _user(db_session, "tracks_validation", "admin")
    source = _source(db_session)
    personal = _source(db_session, "Admin personal", "personal", "ready", admin.id)
    blocked = _source(db_session, "Withdrawn", status="withdrawn")
    _rule(db_session, source.id, school="Keep baseline")
    headers = _login(client, admin)
    baseline = _school_snapshot(db_session)
    valid = _draft(source.id)
    bad_payloads = [[], {}, {"items": [], "extra": True}, {"items": {}}, {"items": [None]}, {"items": [valid] * 11}]
    for field in valid:
        bad_payloads.append({"items": [{key: value for key, value in valid.items() if key != field}]})
    bad_payloads.append({"items": [{**valid, "extra": 1}]})
    for field, value in [
        ("school_name", " "), ("school_name", "x" * 121), ("school_name", 1),
        ("major_name", " "), ("major_name", "x" * 121), ("exam_subject", None),
        ("exam_subject", "x" * 121), ("retest_line", True), ("retest_line", 0),
        ("retest_line", -1), ("retest_line", "350"), ("retest_line", 9223372036854775808),
        ("source_version_id", True), ("source_version_id", 0), ("source_version_id", 9223372036854775808),
        ("admission_ratio", 1), ("admission_ratio", "x" * 33),
    ]:
        bad_payloads.append({"items": [{**valid, field: value}]})
    bad_payloads.append({"items": [_draft(999999), {**valid, "retest_line": True}]})
    for payload in bad_payloads:
        _error(client.put(f"{API}/admin/tracks/schools", json=payload, headers=headers), 422, "VALIDATION_ERROR")
        assert _school_snapshot(db_session) == baseline
    for source_id in (personal.id, blocked.id, 999999):
        _error(client.put(f"{API}/admin/tracks/schools", json={"items": [_draft(source_id)]}, headers=headers), 422, "RULE_SOURCE_UNUSABLE")
        assert _school_snapshot(db_session) == baseline
    for field in ("school_name", "major_name", "exam_subject", "admission_ratio"):
        body = json.dumps({"items": [{**valid, field: chr(0xD800)}]}, ensure_ascii=True).encode("utf-8")
        _error(client.put(f"{API}/admin/tracks/schools", content=body, headers={**headers, "Content-Type": "application/json"}), 422, "VALIDATION_ERROR")
        assert _school_snapshot(db_session) == baseline
    for body in (b"", b"{"):
        _error(client.put(f"{API}/admin/tracks/schools", content=body, headers=headers), 400, "INVALID_JSON")
        assert _school_snapshot(db_session) == baseline
    _error(client.put(f"{API}/admin/tracks/schools", content=b" " * (512 * 1024 + 1), headers=headers), 413, "TEXT_TOO_LARGE")
    assert _school_snapshot(db_session) == baseline
    response = client.put(f"{API}/admin/tracks/schools", headers=headers, json={"items": [_draft(source.id, admission_ratio=None)]})
    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["reason_code"] == "field_unpublished"
    assert response.json()["items"][0]["admission_ratio"] is None
    assert _school_snapshot(db_session)[0] == 1


def test_10_admin_dedup_payload_and_db_duplicates_min_id_merge(client, db_session):
    admin = _user(db_session, "tracks_duplicates", "admin")
    source = _source(db_session)
    kept = _rule(db_session, source.id, " School A ", " Major ")
    _rule(db_session, source.id, "School A", "Major")
    _rule(db_session, source.id, "Gone", "Major")
    _rule(db_session, source.id, " Gone ", " Major ")
    headers = _login(client, admin)
    baseline = _school_snapshot(db_session)
    assert len(baseline[1]) == 4
    duplicates = [_draft(source.id, "School A", "Major"), _draft(source.id, " School A ", " Major ")]
    _error(client.put(f"{API}/admin/tracks/schools", json={"items": duplicates}, headers=headers), 422, "VALIDATION_ERROR")
    assert _school_snapshot(db_session) == baseline
    response = client.put(f"{API}/admin/tracks/schools", json={"items": [_draft(source.id, " School A ", " Major ", retest_line=360), _draft(source.id, "New", "Major")]}, headers=headers)
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert len(items) == 2
    assert items[0]["id"] == kept.id
    assert items[0]["school_name"] == "School A" and items[0]["major_name"] == "Major"
    assert items[0]["retest_line"] == 360
    assert len({(item["school_name"], item["major_name"]) for item in items}) == 2
    assert _school_snapshot(db_session)[0] == 2


def test_11_target_put_validation_and_16384_byte_boundary(client, db_session):
    user = _user(db_session, "tracks_target_limits")
    headers = _login(client, user)
    baseline = _target_snapshot(db_session)
    _error(client.put(f"{API}/tracks/targets/bad", content=b"{", headers=headers), 422, "VALIDATION_ERROR")
    for value in ([], "text", 1, None, True):
        _error(client.put(f"{API}/tracks/targets/cert", content=json.dumps(value).encode(), headers=headers), 422, "VALIDATION_ERROR")
        assert _target_snapshot(db_session) == baseline
    for body in (b'{"x": NaN}', b'{"x": Infinity}', b'{"x": -Infinity}'):
        _error(client.put(f"{API}/tracks/targets/cert", content=body, headers=headers), 422, "VALIDATION_ERROR")
        assert _target_snapshot(db_session) == baseline
    body = json.dumps({"x": chr(0xD800)}, ensure_ascii=True).encode("utf-8")
    _error(client.put(f"{API}/tracks/targets/cert", content=body, headers={**headers, "Content-Type": "application/json"}), 422, "VALIDATION_ERROR")
    assert _target_snapshot(db_session) == baseline
    for body in (b"", b"{"):
        _error(client.put(f"{API}/tracks/targets/cert", content=body, headers=headers), 400, "INVALID_JSON")
        assert _target_snapshot(db_session) == baseline
    _error(client.put(f"{API}/tracks/targets/cert", content=b" " * (512 * 1024 + 1), headers=headers), 413, "TEXT_TOO_LARGE")
    assert _target_snapshot(db_session) == baseline
    target = {"x": "中" * 5458 + "aa"}
    compact = json.dumps(target, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    assert len(compact.encode("utf-8")) == 16384
    response = client.put(f"{API}/tracks/targets/cert", json=target, headers=headers)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"kind", "target", "updated_at"}
    assert response.json()["kind"] == "cert" and response.json()["target"] == target
    assert response.json()["updated_at"].endswith("Z")
    baseline = _target_snapshot(db_session)
    assert baseline[1][0][3] == compact
    _error(client.put(f"{API}/tracks/targets/cert", json={"x": target["x"] + "a"}, headers=headers), 422, "VALIDATION_ERROR")
    assert _target_snapshot(db_session) == baseline
    raw = json.dumps({"x": "short"}, indent=20000).encode("utf-8")
    assert 16384 < len(raw) < 512 * 1024
    response = client.put(f"{API}/tracks/targets/cert", content=raw, headers=headers)
    assert response.status_code == 200 and response.json()["target"] == {"x": "short"}
    response = client.get(f"{API}/tracks/targets", headers=headers)
    assert response.status_code == 200 and response.json() == {**TARGET_DEFAULTS, "cert": {"x": "short"}}


def test_12_targets_get_defaults_and_cross_user_isolation(client, db_session):
    owner = _user(db_session, "tracks_target_owner")
    other = _user(db_session, "tracks_target_other")
    headers = _login(client, owner)
    response = client.get(f"{API}/tracks/targets", headers=headers)
    assert response.status_code == 200 and response.json() == TARGET_DEFAULTS
    assert client.put(f"{API}/tracks/targets/cert", json={"owner": "A"}, headers=headers).status_code == 200
    assert client.put(f"{API}/tracks/targets/competition", json={"safe": True}, headers=headers).status_code == 200
    headers = _login(client, other)
    response = client.get(f"{API}/tracks/targets", headers=headers)
    assert response.status_code == 200 and response.json() == TARGET_DEFAULTS
    assert client.put(f"{API}/tracks/targets/cert", json={"owner": "B"}, headers=headers).status_code == 200
    db_session.expire_all()
    cert_rows = db_session.scalars(select(models.TrackTarget).where(models.TrackTarget.track_kind == "cert")).all()
    assert len(cert_rows) == 2
    assert {row.user_id: json.loads(row.target_json) for row in cert_rows} == {owner.id: {"owner": "A"}, other.id: {"owner": "B"}}
    headers = _login(client, owner)
    dirty = db_session.scalar(select(models.TrackTarget).where(models.TrackTarget.user_id == owner.id, models.TrackTarget.track_kind == "cert"))
    for raw in ('{not json', '{"x": NaN}', '[1,2]', '{"x": Infinity}', '{"x": -Infinity}', r'{"x": "\ud800"}'):
        dirty.target_json = raw
        db_session.commit()
        response = client.get(f"{API}/tracks/targets", headers=headers)
        assert response.status_code == 200, response.text
        assert response.json() == {"kaoyan": {}, "competition": {"safe": True}, "cert": {}}
    response = client.put(f"{API}/tracks/targets/cert", json={"healed": True}, headers=headers)
    assert response.status_code == 200 and response.json()["target"] == {"healed": True}


def test_13_overview_counts_progress_rounding_and_full_seven_day_heat(client, db_session, monkeypatch):
    from app.study.checkins import get_streak

    fixed = _fixed(monkeypatch)
    today = fixed.local_date()
    user = _user(db_session, "tracks_overview")
    headers = _login(client, user)
    assert _overview(client, headers) == {"done": 0, "total": 0, "progress": 0, "heat": [0] * 7, "streak": 0}
    for status in ("done", "done", "todo"):
        _task(db_session, user.id, today, status)
    archived = _task(db_session, user.id, today, "archived")
    db_session.commit()
    assert _overview(client, headers) == {"done": 2, "total": 3, "progress": 67, "heat": [0] * 7, "streak": 0}
    for offset in (5, 3, 2, 0, 7):
        db_session.add(models.DailyCheckin(user_id=user.id, local_date=today - timedelta(days=offset)))
    for offset, count in ((4, 2), (3, 2), (2, 5), (1, 1), (7, 1)):
        for index in range(count):
            db_session.add(models.TaskEvent(task_id=archived.id, owner_id=user.id, kind="completed", local_date=today - timedelta(days=offset)))
    db_session.add(models.TaskEvent(task_id=archived.id, owner_id=user.id, kind="reopened", local_date=today - timedelta(days=6)))
    db_session.commit()
    result = _overview(client, headers)
    assert result == {"done": 2, "total": 3, "progress": 67, "heat": [0, 1, 2, 3, 3, 1, 1], "streak": 1}
    assert result["streak"] == get_streak(_actor(db_session, user), db_session, today=today)
    separate = _user(db_session, "tracks_rounding_independent")
    tasks = [_task(db_session, separate.id, today, "done" if index == 0 else "todo") for index in range(8)]
    db_session.commit()
    headers = _login(client, separate)
    result = _overview(client, headers)
    assert (result["done"], result["total"], result["progress"]) == (1, 8, 12)
    tasks[1].status = "done"
    tasks[2].status = "done"
    db_session.commit()
    result = _overview(client, headers)
    assert (result["done"], result["total"], result["progress"]) == (3, 8, 38)


def test_14_overview_heat_and_tasks_are_owner_scoped(client, db_session, monkeypatch):
    fixed = _fixed(monkeypatch)
    today = fixed.local_date()
    owner = _user(db_session, "tracks_heat_owner")
    other = _user(db_session, "tracks_heat_other")
    task = _task(db_session, owner.id, today, "done")
    for offset in range(7):
        day = today - timedelta(days=offset)
        db_session.add(models.DailyCheckin(user_id=owner.id, local_date=day))
        db_session.add(models.TaskEvent(task_id=task.id, owner_id=owner.id, kind="completed", local_date=day))
    db_session.commit()
    assert _overview(client, _login(client, owner)) == {"done": 1, "total": 1, "progress": 100, "heat": [2] * 7, "streak": 7}
    assert _overview(client, _login(client, other)) == {"done": 0, "total": 0, "progress": 0, "heat": [0] * 7, "streak": 0}
