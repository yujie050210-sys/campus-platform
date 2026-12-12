"""B14 community HTTP compensation and business semantics on private test data."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.auth.service import Actor, hash_password
from app.community import service as chat_service
from app.core.clock import FixedClock, clock
from app.db.models import AuditLog, ChatMessage, ChatReport, ChatRestriction, ChatRoom, RoomEvent, User

API = "/api/v1"
ORIGIN = "http://testserver"
PASSWORD = "b14-synthetic-password"
ROOM_KEYS = {"id", "name", "description", "is_open", "online", "last_seq", "room_kind", "school_id"}
MESSAGE_KEYS = {
    "id", "room_id", "room_seq", "sender", "content", "hidden", "hidden_reason",
    "reply_to", "created_at", "client_message_id",
}


@pytest.fixture(autouse=True)
def _clear_send_log():
    chat_service._send_log.clear()
    try:
        yield
    finally:
        chat_service._send_log.clear()


def _user(db, username, role="student"):
    user = User(
        username=username, password_hash=hash_password(PASSWORD), role=role,
        display_name=username, department="Synthetic department", grade="2026",
        status="active",
    )
    db.add(user)
    db.commit()
    return user


def _actor(db_session, username: str) -> Actor:
    user = db_session.scalar(select(User).where(User.username == username))
    assert user is not None
    return Actor(
        user_id=user.id, role=user.role, session_id=0, status=user.status,
        username=user.username, display_name=user.display_name,
        department=user.department, grade=user.grade,
    )


def _login(client, user):
    response = client.post(
        f"{API}/auth/login", json={"username": user.username, "password": PASSWORD},
        headers={"Origin": ORIGIN},
    )
    assert response.status_code == 200, response.text
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


def _rooms(client, headers):
    response = client.get(f"{API}/rooms", headers=headers)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"items", "restriction"}
    return response.json()


def _room(db, name="Synthetic room", is_open=True, *, school_id=3442, room_kind="campus"):
    rooms = chat_service.ensure_community_rooms(db, school_id or 3442)
    room = next(r for r in rooms if r.room_kind == room_kind)
    room.name, room.description, room.is_open = name, "Synthetic discussion", is_open
    db.commit()
    return room


def _direct_message(db, room_id, sender_id, client_id, text="Synthetic message", seq=1):
    message = ChatMessage(
        room_id=room_id, sender_id=sender_id, client_message_id=client_id,
        content=text, room_seq=seq,
    )
    db.add(message)
    room = db.get(ChatRoom, room_id)
    room.last_seq = max(room.last_seq, seq)
    db.commit()
    return message


def _post(client, headers, room_id, client_id, text="Synthetic message", **values):
    return client.post(
        f"{API}/rooms/{room_id}/messages", headers=headers,
        json={"text": text, "client_message_id": client_id, **values},
    )


def _error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["code"] == code


def _counts(db):
    db.expire_all()
    return tuple(db.scalar(select(func.count()).select_from(model)) for model in (ChatMessage, RoomEvent, ChatReport))


def _snapshot(db):
    db.expire_all()
    result = {}
    for model in (ChatRoom, ChatMessage, RoomEvent, ChatReport, ChatRestriction, AuditLog):
        result[model.__tablename__] = [tuple(row) for row in db.execute(select(model.__table__).order_by(model.id)).all()]
    return result


def test_c01_rooms_default_init_and_shape(client, db_session):
    chat_service._send_log.clear()
    user = _user(db_session, "b14_rooms")
    headers = _login(client, user)
    assert db_session.scalar(select(func.count()).select_from(ChatRoom)) == 0
    result = _rooms(client, headers)
    assert result["restriction"] is None
    assert len(result["items"]) == 4
    item = result["items"][0]
    assert set(item) == ROOM_KEYS
    assert item["id"] > 0
    assert item["name"] == "学习交流室"
    assert item["description"] == "重庆文理学院学生的学习讨论室（演示环境）"
    assert item["is_open"] is True
    assert item["online"] == 0 and item["last_seq"] == 0
    db_session.expire_all()
    stored = db_session.get(ChatRoom, item["id"])
    assert stored is not None and stored.name == item["name"]
    assert _rooms(client, headers) == result
    assert db_session.scalar(select(func.count()).select_from(ChatRoom)) == 4


def test_c02_rooms_restriction_projection_active_expired_revoked(client, db_session):
    chat_service._send_log.clear()
    user = _user(db_session, "b14_restriction")
    admin = _user(db_session, "b14_restriction_admin", "admin")
    headers = _login(client, user)
    _rooms(client, headers)
    now = clock.now().replace(tzinfo=None)
    record = ChatRestriction(
        user_id=user.id, reason="Synthetic active restriction",
        until=now + timedelta(minutes=10), created_by=admin.id,
    )
    db_session.add(record)
    db_session.commit()
    assert _rooms(client, headers)["restriction"] == {
        "reason": "Synthetic active restriction", "until": (now + timedelta(minutes=10)).isoformat(),
    }
    record.until = now - timedelta(minutes=1)
    db_session.commit()
    assert _rooms(client, headers)["restriction"] is None
    record.until = now + timedelta(minutes=10)
    db_session.commit()
    chat_service.revoke_restriction(_actor(db_session, admin.username), db_session, record.id)
    db_session.expire_all()
    assert db_session.get(ChatRestriction, record.id).revoked_at is not None
    assert _rooms(client, headers)["restriction"] is None


def test_c03_messages_before_seq_pagination_and_has_more(client, db_session):
    chat_service._send_log.clear()
    user = _user(db_session, "b14_pagination")
    room = _room(db_session)
    other = _room(db_session, "Other room", school_id=None, room_kind="national")
    for seq in range(1, 106):
        db_session.add(ChatMessage(
            room_id=room.id, sender_id=user.id, client_message_id=f"page-{seq:03}",
            content=f"Message {seq}", room_seq=seq,
        ))
    db_session.commit()
    _direct_message(db_session, other.id, user.id, "other-page", "Not in requested room", 500)
    headers = _login(client, user)
    scenarios = [
        ({}, list(range(76, 106)), True),
        ({"before_seq": 76, "limit": 10}, list(range(66, 76)), True),
        ({"before_seq": 6, "limit": 10}, [1, 2, 3, 4, 5], False),
        ({"before_seq": 1, "limit": 10}, [], False),
        ({"limit": 101}, list(range(6, 106)), True),
        ({"before_seq": 0, "limit": 101}, list(range(6, 106)), True),
    ]
    baseline = _snapshot(db_session)
    for params, expected_sequences, expected_more in scenarios:
        response = client.get(f"{API}/rooms/{room.id}/messages", params=params, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()
        assert set(result) == {"items", "has_more"}
        assert [item["room_seq"] for item in result["items"]] == expected_sequences
        assert result["has_more"] is expected_more
        for item in result["items"]:
            assert set(item) == MESSAGE_KEYS
            assert item["room_id"] == room.id
            assert item["content"] == f"Message {item['room_seq']}"
        assert _snapshot(db_session) == baseline


def test_c04_messages_room_not_found_404(client, db_session):
    chat_service._send_log.clear()
    headers = _login(client, _user(db_session, "b14_missing_room"))
    baseline = _snapshot(db_session)
    _error(client.get(f"{API}/rooms/999999/messages", headers=headers), 404, "NOT_FOUND")
    assert _snapshot(db_session) == baseline


def test_c05_events_after_seq_incremental_and_through_seq(client, db_session):
    chat_service._send_log.clear()
    user = _user(db_session, "b14_events")
    admin = _user(db_session, "b14_events_admin", "admin")
    headers = _login(client, user)
    room_id = _rooms(client, headers)["items"][0]["id"]
    response = _post(client, headers, room_id, "events-first", "First event message")
    assert response.status_code == 200, response.text
    first = response.json()["message"]
    response = _post(client, headers, room_id, "events-second", "Second event message")
    assert response.status_code == 200, response.text
    second = response.json()["message"]
    chat_service.hide_message(_actor(db_session, admin.username), db_session, first["id"], "Synthetic hidden reason")
    baseline = _snapshot(db_session)
    response = client.get(f"{API}/rooms/{room_id}/events", params={"after_seq": 0}, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    assert set(result) == {"items", "through_seq", "has_more"}
    assert result["through_seq"] == 3
    assert [item["seq"] for item in result["items"]] == [1, 2, 3]
    assert [item["type"] for item in result["items"]] == ["message.created", "message.created", "message.hidden"]
    assert [item["message"]["id"] for item in result["items"]] == [first["id"], second["id"], first["id"]]
    for event in result["items"]:
        assert set(event) == {"seq", "type", "created_at", "message"}
        assert set(event["message"]) == MESSAGE_KEYS
    assert result["items"][-1]["message"]["hidden"] is True
    assert result["items"][-1]["message"]["content"] == ""
    assert result["items"][-1]["message"]["hidden_reason"] == "Synthetic hidden reason"
    response = client.get(f"{API}/rooms/{room_id}/events", params={"after_seq": 1}, headers=headers)
    assert response.status_code == 200, response.text
    assert [event["seq"] for event in response.json()["items"]] == [2, 3]
    assert response.json()["through_seq"] == 3
    for after_seq in (3, 77):
        response = client.get(f"{API}/rooms/{room_id}/events", params={"after_seq": after_seq}, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json() == {"items": [], "through_seq": after_seq, "has_more": False}
    assert _snapshot(db_session) == baseline


def test_c06_post_message_idempotent_replay(client, db_session, monkeypatch):
    chat_service._send_log.clear()
    monkeypatch.setattr(chat_service, "clock", FixedClock(datetime(2026, 11, 21, 4, tzinfo=timezone.utc)))
    user = _user(db_session, "b14_replay")
    headers = _login(client, user)
    room_id = _rooms(client, headers)["items"][0]["id"]
    original = None
    for attempt in range(6):
        response = _post(client, headers, room_id, "same-client-id", " Replay content ")
        assert response.status_code == 200, response.text
        assert set(response.json()) == {"message", "replayed"}
        assert response.json()["replayed"] is (attempt > 0)
        if original is None:
            original = response.json()["message"]
            assert original["content"] == "Replay content"
        assert response.json()["message"] == original
        assert _counts(db_session) == (1, 1, 0)
    for index in range(4):
        response = _post(client, headers, room_id, f"new-after-replay-{index}")
        assert response.status_code == 200 and response.json()["replayed"] is False
    assert _counts(db_session) == (5, 5, 0)
    baseline = _snapshot(db_session)
    response = _post(client, headers, room_id, "same-client-id", "Ignored replacement")
    assert response.status_code == 200 and response.json() == {"message": original, "replayed": True}
    assert _snapshot(db_session) == baseline
    _error(_post(client, headers, room_id, "sixth-unique-id"), 409, "RATE_LIMITED")
    assert _snapshot(db_session) == baseline


def test_c07_post_message_reply_to_same_room_and_cross_room(client, db_session):
    chat_service._send_log.clear()
    user = _user(db_session, "b14_reply")
    admin = _user(db_session, "b14_reply_admin", "admin")
    room = _room(db_session)
    other = _room(db_session, "Other reply room", school_id=None, room_kind="national")
    parent = _direct_message(db_session, room.id, user.id, "reply-parent", "Parent content")
    foreign = _direct_message(db_session, other.id, user.id, "foreign-parent")
    headers = _login(client, user)
    response = _post(client, headers, room.id, "same-room-reply", "Reply content", reply_to=parent.id)
    assert response.status_code == 200, response.text
    reply = response.json()["message"]
    assert reply["reply_to"] == {"id": parent.id, "name": user.display_name, "content": "Parent content", "hidden": False}
    db_session.expire_all()
    assert db_session.get(ChatMessage, reply["id"]).reply_to_id == parent.id
    chat_service.hide_message(_actor(db_session, admin.username), db_session, parent.id, "Hidden parent")
    response = client.get(f"{API}/rooms/{room.id}/messages", headers=headers)
    assert response.status_code == 200, response.text
    projected = next(item for item in response.json()["items"] if item["id"] == reply["id"])
    assert projected["reply_to"] == {"id": parent.id, "name": user.display_name, "content": "", "hidden": True}
    hidden_parent = next(item for item in response.json()["items"] if item["id"] == parent.id)
    assert hidden_parent["content"] == "" and hidden_parent["hidden"] is True
    baseline = _snapshot(db_session)
    for reply_id, client_id in ((foreign.id, "cross-room-reply"), (999999, "missing-parent-reply")):
        _error(_post(client, headers, room.id, client_id, reply_to=reply_id), 422, "VALIDATION_ERROR")
        assert _snapshot(db_session) == baseline


def test_c08_post_message_validation_422(client, db_session):
    chat_service._send_log.clear()
    user = _user(db_session, "b14_validation")
    headers = _login(client, user)
    room_id = _rooms(client, headers)["items"][0]["id"]
    baseline = _snapshot(db_session)
    scenarios = [
        ({"text": "", "client_message_id": "valid-id"}, "text", "string_too_short"),
        ({"text": "x" * 2001, "client_message_id": "valid-id"}, "text", "string_too_long"),
        ({"text": "Valid text", "client_message_id": "abc"}, "client_message_id", "string_too_short"),
        ({"text": "Valid text", "client_message_id": "x" * 65}, "client_message_id", "string_too_long"),
    ]
    for payload, field, error_type in scenarios:
        response = client.post(f"{API}/rooms/{room_id}/messages", json=payload, headers=headers)
        assert response.status_code == 422, response.text
        result = response.json()
        assert "code" not in result
        assert set(result) == {"detail"} and len(result["detail"]) == 1
        assert result["detail"][0]["loc"] == ["body", field]
        assert result["detail"][0]["type"] == error_type
        assert _snapshot(db_session) == baseline
    _error(_post(client, headers, room_id, "whitespace-only", "   "), 422, "VALIDATION_ERROR")
    assert _snapshot(db_session) == baseline


def test_c09_post_message_restricted_403_and_closed_room_404(client, db_session):
    chat_service._send_log.clear()
    user = _user(db_session, "b14_forbidden")
    admin = _user(db_session, "b14_forbidden_admin", "admin")
    room = _room(db_session)
    closed = _room(db_session, "Closed room", False, school_id=None, room_kind="national")
    restriction = ChatRestriction(user_id=user.id, reason="Synthetic permanent restriction", until=None, created_by=admin.id)
    db_session.add(restriction)
    db_session.commit()
    headers = _login(client, user)
    baseline = _snapshot(db_session)
    for room_id, client_id, status, code in (
        (room.id, "restricted-message", 403, "FORBIDDEN"),
        (closed.id, "closed-room-message", 404, "NOT_FOUND"),
        (999999, "missing-room-message", 404, "NOT_FOUND"),
    ):
        _error(_post(client, headers, room_id, client_id), status, code)
        assert _snapshot(db_session) == baseline


def test_c10_post_message_rate_limited_409(client, db_session, monkeypatch):
    chat_service._send_log.clear()
    monkeypatch.setattr(chat_service, "clock", FixedClock(datetime(2026, 11, 21, 4, tzinfo=timezone.utc)))
    user = _user(db_session, "b14_rate")
    headers = _login(client, user)
    room_id = _rooms(client, headers)["items"][0]["id"]
    ids = []
    for index in range(5):
        response = _post(client, headers, room_id, f"rate-client-{index}")
        assert response.status_code == 200, response.text
        assert response.json()["replayed"] is False
        ids.append(response.json()["message"]["id"])
        assert response.json()["message"]["room_seq"] == index + 1
    assert len(set(ids)) == 5 and _counts(db_session) == (5, 5, 0)
    baseline = _snapshot(db_session)
    _error(_post(client, headers, room_id, "rate-client-sixth"), 409, "RATE_LIMITED")
    assert _snapshot(db_session) == baseline
    assert db_session.scalar(select(func.count()).select_from(ChatMessage).where(ChatMessage.client_message_id == "rate-client-sixth")) == 0


def test_c11_report_message_create_and_not_found(client, db_session):
    chat_service._send_log.clear()
    author = _user(db_session, "b14_report_author")
    reporter = _user(db_session, "b14_reporter")
    room = _room(db_session)
    message = _direct_message(db_session, room.id, author.id, "reportable-message")
    headers = _login(client, reporter)
    response = client.post(f"{API}/chat/messages/{message.id}/report", json={"reason": "Synthetic report reason"}, headers=headers)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"ok", "report_id"} and response.json()["ok"] is True
    assert _counts(db_session) == (1, 0, 1)
    record = db_session.get(ChatReport, response.json()["report_id"])
    assert record is not None
    assert (record.message_id, record.reporter_id, record.reason, record.status) == (message.id, reporter.id, "Synthetic report reason", "pending")
    assert record.handler_id is None and record.resolution == ""
    baseline = _snapshot(db_session)
    _error(client.post(f"{API}/chat/messages/999999/report", json={"reason": "Missing report target"}, headers=headers), 404, "NOT_FOUND")
    assert _snapshot(db_session) == baseline


def test_c12_community_endpoints_auth_matrix(client, db_session):
    chat_service._send_log.clear()
    student = _user(db_session, "b14_auth_student")
    admin = _user(db_session, "b14_auth_admin", "admin")
    room = _room(db_session)
    message = _direct_message(db_session, room.id, student.id, "auth-existing-message")
    endpoints = [
        ("GET", "/rooms", None),
        ("GET", f"/rooms/{room.id}/messages", None),
        ("GET", f"/rooms/{room.id}/events", None),
        ("POST", f"/rooms/{room.id}/messages", {"text": "Valid auth message", "client_message_id": "auth-valid-message"}),
        ("POST", f"/chat/messages/{message.id}/report", {"reason": "Valid auth report"}),
    ]
    baseline = _snapshot(db_session)
    for method, path, payload in endpoints:
        _error(client.request(method, API + path, json=payload, headers={"Origin": ORIGIN}), 401, "UNAUTHORIZED")
        assert _snapshot(db_session) == baseline
    headers = _login(client, admin)
    baseline = _snapshot(db_session)
    for method, path, payload in endpoints:
        _error(client.request(method, API + path, json=payload, headers=headers), 403, "FORBIDDEN")
        assert _snapshot(db_session) == baseline
    headers = _login(client, student)
    baseline = _snapshot(db_session)
    for method, path, payload in endpoints[:3]:
        response = client.request(method, API + path, headers=headers)
        assert response.status_code == 200, response.text
    for method, path, payload in endpoints[3:]:
        _error(client.request(method, API + path, json=payload, headers={"Origin": ORIGIN}), 403, "CSRF_INVALID")
        assert _snapshot(db_session) == baseline
