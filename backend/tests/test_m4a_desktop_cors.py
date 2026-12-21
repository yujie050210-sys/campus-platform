"""The local release disables Tauri CORS and native bearer entry points."""
import pytest
from tests.conftest import owner_session

BAD_ORIGINS = ('null', 'http://tauri.localhost', 'https://tauri.localhost',
    'http://tauri.localhost/path', 'http://tauri.localhost.evil.example',
    'http://sub.tauri.localhost', 'http://127.0.0.1:8001',
    'http://127.0.0.1:8000, https://evil.example')


@pytest.mark.parametrize('origin', BAD_ORIGINS)
@pytest.mark.parametrize('method', ['GET', 'POST', 'OPTIONS'])
def test_external_and_native_origins_never_receive_cors_grants(client, origin, method):
    response = client.request(method, '/api/v1/system/session', headers={'Origin': origin}, json={'ticket': 'invalid'})
    assert response.status_code == 403 and response.json()['code'] == 'ORIGIN_REJECTED'
    assert 'access-control-allow-origin' not in response.headers


def test_browser_session_cannot_be_used_as_bearer(client):
    owner_session(client)
    from app.auth.workspace import cookie_name
    raw = client.cookies[cookie_name(client.app.state.binding.workspace_id)]
    mixed = client.get('/api/v1/system/bootstrap', headers={'Authorization': 'Bearer ' + raw})
    assert mixed.status_code == 401
    client.cookies.clear()
    assert client.get('/api/v1/system/bootstrap', headers={'Authorization': 'Bearer ' + raw, 'X-Client-Mode': 'desktop'}).status_code == 401


def test_old_auth_endpoints_and_native_config_are_retired(client):
    from app.core.config import settings
    assert settings.desktop_origins_list == []
    for path in ('config', 'me', 'sessions'):
        assert client.get('/api/v1/auth/' + path).status_code == 404
    assert client.post('/api/v1/auth/login', json={}).status_code == 404
