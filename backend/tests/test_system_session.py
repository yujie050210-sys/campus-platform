"""Local release security and fixed session/bootstrap contracts."""
import pytest


def exchange(client):
    app = client.app
    ticket = app.state.tickets.issue(app.state.binding.workspace_id, 1)
    response = client.post('/api/v1/system/session', json={'ticket': ticket})
    assert response.status_code == 200, response.text
    return response, ticket


def test_session_and_bootstrap_contract(client):
    response, ticket = exchange(client)
    assert set(response.json()) == {'workspace_id', 'generation', 'csrf_token', 'expires_at'}
    cookie = response.headers['set-cookie']
    assert 'HttpOnly' in cookie and 'SameSite=strict' in cookie and 'Path=/api/v1' in cookie
    assert response.headers['cache-control'] == 'no-store'
    bootstrap = client.get('/api/v1/system/bootstrap')
    assert bootstrap.status_code == 200
    body = bootstrap.json()
    assert set(body) == {'auth_mode', 'workspace_id', 'generation', 'owner_id', 'is_demo', 'profile',
                         'capabilities', 'generation_model', 'embedding_model', 'csrf_token', 'expires_at'}
    assert body['auth_mode'] == 'local' and body['capabilities']['govern'] is True
    assert body['capabilities']['desktop_gateway'] is False
    assert client.post('/api/v1/system/session', json={'ticket': ticket}).json()['code'] == 'TICKET_INVALID'


def test_cookie_writes_require_csrf_origin_and_workspace(client):
    response, _ = exchange(client)
    body = response.json()
    headers = {'X-CSRF-Token': body['csrf_token'], 'X-Workspace-Id': body['workspace_id'],
               'X-Workspace-Generation': str(body['generation'])}
    url = '/api/v1/settings/profile'
    assert client.patch(url, json={'department': '人工智能学院'}, headers=headers).status_code == 200
    assert client.patch(url, json={'role': 'admin'}, headers=headers).status_code == 422
    assert client.patch(url, json={}, headers={**headers, 'X-Workspace-Generation': '0'}).json()['code'] == 'WORKSPACE_STALE'
    assert client.patch(url, json={}, headers={**headers, 'X-Workspace-Id': 'wrong'}).status_code == 409
    assert client.patch(url, json={}).json()['code'] == 'CSRF_INVALID'
    assert client.get('/api/v1/system/bootstrap', headers={'Authorization': 'Bearer fake'}).status_code == 401


@pytest.mark.parametrize('origin', ['null', 'http://evil.example', 'http://127.0.0.1:8001', 'http://127.0.0.1:8000, http://evil.example'])
def test_invalid_origin_rejected(client, origin):
    assert client.get('/health/live', headers={'Origin': origin}).status_code == 403


@pytest.mark.parametrize('host', ['localhost:8000', 'evil.example', '127.0.0.1:8001'])
def test_host_is_bound_to_listener(client, host):
    assert client.get('/health/live', headers={'Host': host}).status_code == 400


def test_ticket_expiry_native_and_reissue():
    from app.auth.workspace import LaunchTickets
    now = [0]
    tickets = LaunchTickets(lambda: now[0])
    first = tickets.issue('workspace', 1)
    second = tickets.issue('workspace', 1)
    from app.core.errors import AppError
    with pytest.raises(AppError):
        tickets.consume(first, 'workspace', 1)
    now[0] = 60
    with pytest.raises(AppError):
        tickets.consume(second, 'workspace', 1)
    with pytest.raises(RuntimeError):
        tickets.issue('workspace', 1, channel='native')


def test_ticket_concurrent_consumption_is_once():
    from concurrent.futures import ThreadPoolExecutor
    from app.auth.workspace import LaunchTickets
    from app.core.errors import AppError
    store = LaunchTickets()
    raw = store.issue('workspace', 1)
    def consume(_):
        try:
            store.consume(raw, 'workspace', 1)
            return True
        except AppError:
            return False
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(consume, range(8))) == 1


def test_duplicate_headers_missing_origin_and_workspace(client):
    response, _ = exchange(client)
    body = response.json()
    client.headers.pop('Origin')
    assert client.get('/api/v1/system/bootstrap').status_code == 200
    assert client.post('/api/v1/system/session', json={'ticket': 'short'}).json()['code'] == 'ORIGIN_REJECTED'
    client.headers['Origin'] = 'http://127.0.0.1:8000'
    assert client.post('/api/v1/system/session', json={'ticket': 'short'}).json()['code'] == 'TICKET_INVALID'
    assert client.get('/health/live', headers=[('Host', '127.0.0.1:8000'), ('Host', '127.0.0.1:8000')]).status_code == 400
    assert client.get('/health/live', headers=[('Origin', 'http://127.0.0.1:8000'), ('Origin', 'http://127.0.0.1:8000')]).status_code == 403
    csrf = body['csrf_token']
    assert client.patch('/api/v1/settings/profile', json={}, headers={'X-CSRF-Token': csrf}).status_code == 422
    assert client.patch('/api/v1/settings/profile', json={}, headers=[('X-CSRF-Token', csrf), ('X-CSRF-Token', csrf)]).json()['code'] == 'CSRF_INVALID'


def test_session_revoke_and_domain_separation(client):
    from app.auth.service import token_hash
    from app.auth.workspace import cookie_name
    from app.core.db import SessionLocal
    from app.db.models import UserSession
    from app.core.clock import clock
    from sqlalchemy import select
    response, _ = exchange(client)
    workspace = response.json()['workspace_id']
    raw = client.cookies[cookie_name(workspace)]
    assert token_hash(raw, workspace) != token_hash(raw, workspace, 'native')
    assert token_hash(raw, workspace) != token_hash(raw, 'another-workspace')
    with SessionLocal() as db:
        session = db.scalar(select(UserSession).where(UserSession.token_hash == token_hash(raw, workspace)))
        assert session is not None
        session.revoked_at = clock.now().replace(tzinfo=None)
        db.commit()
    assert client.get('/api/v1/system/bootstrap').status_code == 401


def test_session_ticket_rate_limit(client):
    for _ in range(10):
        assert client.post('/api/v1/system/session', json={'ticket': 'invalid'}).status_code == 401
    response = client.post('/api/v1/system/session', json={'ticket': 'invalid'})
    assert response.status_code == 429 and int(response.headers['Retry-After']) > 0
