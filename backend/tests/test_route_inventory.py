"""The frozen API inventory is checked independently in AST and the mounted app."""
import ast
import pytest
from collections import Counter
from pathlib import Path

METHODS = {'get', 'post', 'patch', 'delete', 'put'}
MODULES = {'admin': 30, 'study': 22, 'conversations': 13, 'settings': 9, 'wiki': 9,
           'academics': 7, 'knowledge': 7, 'agent': 4, 'notifications': 4, 'system': 3,
           'privacy': 2, 'sync': 2}


def test_112_single_method_routes_and_114_mounted_methods(client):
    from fastapi.routing import APIRoute
    root = Path(__file__).resolve().parents[1] / 'app'
    expected = set()
    method_counts = Counter()
    for module, count in MODULES.items():
        tree = ast.parse((root / module / 'routes.py').read_text(encoding='utf-8'))
        prefix = ''
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name) and node.value.func.id == 'APIRouter':
                prefix = next((k.value.value for k in node.value.keywords if k.arg == 'prefix'), '')
        found = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in node.decorator_list:
                    if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and isinstance(d.func.value, ast.Name) and d.func.value.id == 'router' and d.func.attr in METHODS:
                        pair = (d.func.attr.upper(), '/api/v1' + prefix + d.args[0].value)
                        assert pair not in expected
                        expected.add(pair)
                        method_counts[pair[0]] += 1
                        found.append(pair)
        assert len(found) == count, (module, found)
    assert len(expected) == 112
    assert method_counts == {'GET': 52, 'POST': 41, 'PATCH': 9, 'DELETE': 6, 'PUT': 4}
    # OpenAPI stays disabled in release; use FastAPI's flattened route view.
    from fastapi.openapi.utils import get_openapi
    schema = get_openapi(title='inventory', version='1', routes=client.app.routes)
    mounted = {(method.upper(), path) for path, data in schema['paths'].items() if path.startswith('/api/v1/') for method in data if method.upper() in {'GET', 'HEAD', 'POST', 'PATCH', 'DELETE', 'PUT'}}
    combined = {('GET', '/api/v1/library/{document_id}/file'), ('HEAD', '/api/v1/library/{document_id}/file')}
    assert mounted == expected | combined
    assert len(mounted) == 114
    assert client.get('/api/v1/auth/me').status_code == 404
    assert client.get('/api/v1/rooms').status_code == 404


def test_all_30_retired_methods_and_websocket_are_unmounted(client):
    retired = [
        ('GET', '/auth/config'), ('POST', '/auth/login'), ('POST', '/auth/register'),
        ('POST', '/auth/logout'), ('GET', '/auth/me'), ('PATCH', '/auth/password'),
        ('GET', '/auth/sessions'), ('DELETE', '/auth/sessions/1'),
        ('GET', '/admin/users'), ('PATCH', '/admin/users/1'), ('GET', '/admin/learners/1/summary'),
        ('GET', '/tracks/schools'), ('GET', '/tracks/targets'), ('PUT', '/tracks/targets/kaoyan'),
        ('GET', '/tracks/overview'), ('PUT', '/admin/tracks/schools'),
        ('GET', '/rooms'), ('GET', '/rooms/1/messages'), ('POST', '/rooms/1/messages'),
        ('GET', '/rooms/1/events'), ('POST', '/chat/messages/1/report'),
        ('POST', '/community/feed/checkins'), ('DELETE', '/community/feed/checkins'),
        ('GET', '/community/presence'), ('GET', '/admin/chat-reports'),
        ('PATCH', '/admin/chat-reports/1'), ('GET', '/admin/chat-restrictions'),
        ('POST', '/admin/chat-restrictions'), ('POST', '/admin/chat-restrictions/1/revoke'),
        ('POST', '/study/focus/heartbeat'),
    ]
    assert len(retired) == 30
    for method, path in retired:
        response = client.request(method, '/api/v1' + path, json={} if method != 'GET' else None)
        assert response.status_code == 404, (method, path, response.text)
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect('/ws'):
            pytest.fail('retired websocket unexpectedly accepted')
