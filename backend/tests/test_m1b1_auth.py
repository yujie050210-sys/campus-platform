"""M1-B1 desktop Bearer/session and cookie-free first-frame WebSocket tests."""
from __future__ import annotations

import asyncio
import json

import pytest
from sqlalchemy import select
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from app.auth import routes
from app.auth.service import hash_password
from app.community import service as chat
from app.community import ws as ws_module
from app.core import redis_bus
from app.core.config import settings
from app.db.models import ChatRestriction, User, UserSession

API = '/api/v1/auth'
PASSWORD = 'M1b1-Synthetic-Pass-2026'
BROWSER_KEYS = {'user', 'csrf_token', 'expires_at', 'demo_mode', 'model_provider'}
SESSION_KEYS = {'id', 'user_agent', 'ip_hint', 'created_at', 'expires_at', 'is_current'}


@pytest.fixture(autouse=True)
def reset_throttles_and_bus():
    routes._LOGIN_THROTTLE.reset()
    routes._REGISTER_THROTTLE.reset()
    redis_bus._bus_singleton = None
    yield
    routes._LOGIN_THROTTLE.reset()
    routes._REGISTER_THROTTLE.reset()
    redis_bus._bus_singleton = None


@pytest.fixture
def user(db_session):
    account = User(username='m1b1_user', password_hash=hash_password(PASSWORD), role='student',
                   display_name='合成用户', department='', grade='', status='active')
    db_session.add(account)
    db_session.commit()
    return account


def login(client, username='m1b1_user', desktop=True):
    headers = {'Origin': 'http://testserver'}
    if desktop:
        headers['X-Client-Mode'] = 'DeSkToP'
    response = client.post(API + '/login', json={'username': username, 'password': PASSWORD}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def bearer(token, **headers):
    return {'Authorization': 'bEaReR ' + token, **headers}


def ws_scope(client, room_id, origin=None):
    """Explicit scope deliberately contains neither cookie nor CSRF header."""
    headers = [(b'host', b'testserver'), (b'connection', b'upgrade'),
               (b'sec-websocket-key', b'testserver=='), (b'sec-websocket-version', b'13')]
    if origin is not None:
        headers.append((b'origin', origin.encode()))
    scope = {'type': 'websocket', 'path': '/ws', 'raw_path': b'/ws', 'root_path': '',
             'scheme': 'ws', 'query_string': f'room_id={room_id}&last_event_seq=0'.encode(),
             'headers': headers, 'client': ('synthetic-client', 50000), 'server': ('testserver', 80),
             'subprotocols': [], 'state': client.app_state.copy(),
             'extensions': {'websocket.http.response': {}}}
    return WebSocketTestSession(client.app, scope, client._portal_factory)


def consume_sync(connection):
    assert connection.receive_json()['type'] == 'sync.begin'
    while connection.receive_json()['type'] != 'sync.end':
        pass
    assert connection.receive_json()['type'] == 'presence'


def close_evidence(connection):
    frames = []
    for _ in range(8):
        try:
            frames.append(connection.receive_json())
        except WebSocketDisconnect as exc:
            return frames, exc.code
    raise AssertionError('expected CLOSE_SESSION after revocation')


class TestDesktopBearer:
    def test_desktop_login_and_register_only_add_session_token(self, client, user):
        desktop = login(client)
        assert set(desktop) == BROWSER_KEYS | {'session_token'}
        assert desktop['session_token'] == client.cookies.get(settings.session_cookie)
        browser = login(client, desktop=False)
        assert set(browser) == BROWSER_KEYS
        for name, mode, status in [('m1b1_register_browser', None, 201), ('m1b1_register_desktop', 'DESKTOP', 201)]:
            headers = {'Origin': 'http://testserver'}
            if mode:
                headers['X-Client-Mode'] = mode
            response = client.post(API + '/register', json={'username': name, 'password': PASSWORD}, headers=headers)
            assert response.status_code == status, response.text
            assert set(response.json()) == BROWSER_KEYS | ({'session_token'} if mode else set())
            if mode:
                assert response.json()['session_token'] == client.cookies.get(settings.session_cookie)

    def test_bearer_me_and_write_logout_without_cookie_or_csrf(self, client, user):
        token = login(client)['session_token']
        client.cookies.clear()
        assert client.get(API + '/me', headers=bearer(token)).status_code == 200
        result = client.post(API + '/logout', headers=bearer(token))
        assert result.status_code == 200 and result.json() == {'ok': True}
        assert client.get(API + '/me', headers=bearer(token)).status_code == 401

    def test_cookie_write_still_requires_csrf_and_malformed_header_falls_back(self, client, user):
        data = login(client)
        assert client.post(API + '/logout').status_code == 403
        for malformed in ('Bearer', 'Bearer ', 'Basic bad'):
            response = client.post(API + '/logout', headers={'Authorization': malformed})
            assert response.status_code == 403 and response.json()['code'] == 'CSRF_INVALID'
        assert client.post(API + '/logout', headers={'X-CSRF-Token': data['csrf_token']}).status_code == 200

    def test_bearer_origin_and_invalid_token(self, client, user):
        token = login(client)['session_token']
        client.cookies.clear()
        for origin in ('http://tauri.localhost', 'https://tauri.localhost'):
            assert client.get(API + '/me', headers=bearer(token, Origin=origin)).status_code == 200
        for origin in ('http://evil.invalid', 'http://tauri.localhost/path', 'ftp://tauri.localhost'):
            response = client.get(API + '/me', headers=bearer(token, Origin=origin))
            assert response.status_code == 403 and response.json()['code'] == 'ORIGIN_REJECTED'
        assert client.get(API + '/me', headers=bearer('invalid-synthetic-token')).status_code == 401

    def test_bearer_wins_over_cookie_even_if_bearer_is_invalid(self, client, user, db_session):
        token = login(client)['session_token']
        other = User(username='m1b1_other', password_hash=hash_password(PASSWORD), role='student',
                     display_name='合成另一用户', department='', grade='', status='active')
        db_session.add(other)
        db_session.commit()
        login(client, 'm1b1_other')
        response = client.get(API + '/me', headers=bearer(token))
        assert response.status_code == 200 and response.json()['user']['id'] == user.id
        assert client.get(API + '/me', headers=bearer('invalid-synthetic-token')).status_code == 401


class TestDesktopSessions:
    def test_active_sessions_exact_keys_order_and_idor(self, client, user, db_session):
        old = login(client)['session_token']
        current = login(client)['session_token']
        other = User(username='m1b1_other', password_hash=hash_password(PASSWORD), role='student',
                     display_name='合成另一用户', department='', grade='', status='active')
        db_session.add(other)
        db_session.commit()
        foreign = login(client, 'm1b1_other')['session_token']
        client.cookies.clear()
        response = client.get(API + '/sessions', headers=bearer(current))
        assert response.status_code == 200
        rows = response.json()['items']
        assert len(rows) == 2 and all(set(row) == SESSION_KEYS for row in rows)
        assert [row['is_current'] for row in rows] == [True, False]
        assert [row['created_at'] for row in rows] == sorted([row['created_at'] for row in rows], reverse=True)
        foreign_row = client.get(API + '/sessions', headers=bearer(foreign)).json()['items'][0]
        for target in (foreign_row['id'], 999999):
            denied = client.delete(API + f'/sessions/{target}', headers=bearer(current))
            assert denied.status_code == 404 and denied.json()['code'] == 'NOT_FOUND'
        assert client.get(API + '/me', headers=bearer(old)).status_code == 200

    def test_revoke_other_device_closes_only_target_ws(self, client, user, db_session):
        target = login(client)['session_token']
        current = login(client)['session_token']
        client.cookies.clear()
        rows = client.get(API + '/sessions', headers=bearer(current)).json()['items']
        target_id = next(row['id'] for row in rows if not row['is_current'])
        room = chat.default_room(db_session).id
        db_session.commit()
        with ws_scope(client, room) as target_connection, ws_scope(client, room) as current_connection:
            target_connection.send_json({'type': 'auth', 'token': target})
            consume_sync(target_connection)
            current_connection.send_json({'type': 'auth', 'token': current})
            consume_sync(current_connection)
            response = client.delete(API + f'/sessions/{target_id}', headers=bearer(current))
            assert response.status_code == 200 and response.json() == {'ok': True}
            assert client.get(API + '/me', headers=bearer(target)).status_code == 401
            assert client.get(API + '/me', headers=bearer(current)).status_code == 200
            frames, code = close_evidence(target_connection)
            assert frames[-1] == ws_module._SESSION_CLOSED
            assert code == ws_module.CLOSE_SESSION
            current_connection.send_json({'type': 'ping'})
            for _ in range(8):
                frame = current_connection.receive_json()
                assert frame['type'] in {'presence', 'pong'}
                if frame['type'] == 'pong':
                    break
            else:
                pytest.fail('current session WebSocket did not answer ping after target revocation')
        assert len(client.get(API + '/sessions', headers=bearer(current)).json()['items']) == 1

    def test_revoke_current_session(self, client, user):
        token = login(client)['session_token']
        client.cookies.clear()
        current = client.get(API + '/sessions', headers=bearer(token)).json()['items'][0]
        assert current['is_current']
        assert client.delete(API + f'/sessions/{current["id"]}', headers=bearer(token)).status_code == 200
        assert client.get(API + '/me', headers=bearer(token)).status_code == 401


class TestWsFirstFrameAuth:
    def test_no_cookie_no_origin_no_csrf_receives_sync(self, client, user, db_session, monkeypatch):
        token = login(client)['session_token']
        room = chat.default_room(db_session).id
        db_session.commit()
        def forbidden_call(*args):
            raise AssertionError('first-frame Bearer must not call cookie CSRF helper')
        monkeypatch.setattr(ws_module, '_nonbrowser_csrf_ok', forbidden_call)
        with ws_scope(client, room) as connection:
            connection.send_json({'type': 'auth', 'token': token})
            consume_sync(connection)
            connection.send_json({'type': 'ping'})
            assert connection.receive_json()['type'] == 'pong'

    def test_first_frame_evil_origin_rejected(self, client, user, db_session):
        token = login(client)['session_token']
        room = chat.default_room(db_session).id
        db_session.commit()
        with ws_scope(client, room, 'http://evil.invalid') as connection:
            connection.send_json({'type': 'auth', 'token': token})
            with pytest.raises(WebSocketDisconnect) as exc:
                connection.receive_json()
            assert exc.value.code == ws_module.CLOSE_FORBIDDEN

    def test_first_frame_bad_json_kind_token_and_missing_token(self, client, user, db_session):
        room = chat.default_room(db_session).id
        db_session.commit()
        for raw in ('{bad', '[]', '{"type":"ping"}', '{"type":"auth"}',
                    '{"type":"auth","token":42}', '{"type":"auth","token":"invalid-synthetic"}'):
            with ws_scope(client, room) as connection:
                connection.send_text(raw)
                with pytest.raises(WebSocketDisconnect) as exc:
                    connection.receive_json()
                assert exc.value.code == ws_module.CLOSE_SESSION

    def test_first_frame_timeout(self, client, user, db_session, monkeypatch):
        room = chat.default_room(db_session).id
        db_session.commit()
        original = asyncio.wait_for
        def short_wait(awaitable, timeout):
            return original(awaitable, timeout=0.02)
        monkeypatch.setattr(ws_module.asyncio, 'wait_for', short_wait)
        with ws_scope(client, room) as connection:
            with pytest.raises(WebSocketDisconnect) as exc:
                connection.receive_json()
            assert exc.value.code == ws_module.CLOSE_SESSION

    def test_first_frame_restricted_accepts_once_and_sends_error(self, client, user, db_session):
        token = login(client)['session_token']
        room = chat.default_room(db_session).id
        db_session.add(ChatRestriction(user_id=user.id, reason='合成限制', until=None, created_by=user.id))
        db_session.commit()
        with ws_scope(client, room) as connection:
            connection.send_json({'type': 'auth', 'token': token})
            assert connection.receive_json() == {'type': 'error', 'code': 'RESTRICTED', 'message': '你已被限制发言'}
            with pytest.raises(WebSocketDisconnect) as exc:
                connection.receive_json()
            assert exc.value.code == 4003
