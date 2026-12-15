"""Controlled synthetic launch/session/write probe; never opens a user's DB."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

backend = Path(__file__).resolve().parents[2] / 'backend'
sys.path.insert(0, str(backend))

with TemporaryDirectory(prefix='campus-local-smoke-') as directory:
    root = Path(directory)
    previous = Path.cwd()
    try:
        os.chdir(root)
        os.environ.update(DATABASE_URL='sqlite:///' + (root / 'app.db').as_posix(),
            FILE_STORAGE_ROOT=str(root / 'files'), EVAL_EXPORT_DIR=str(root / 'eval'),
            AUTH_MODE='local', SCHOOL_ID='3442', DEMO_MODE='false', REDIS_URL='',
            ALLOWED_ORIGINS='', DESKTOP_ORIGINS='', MODEL_PROVIDER='mock',
            LLM_API_KEY='', LLM_KEY_MASTER_SECRET='', FRONTEND_DIST=str(root / 'missing-dist'))
        from fastapi.testclient import TestClient
        from app.main import create_app
        from app.core.db import engine
        app = create_app(startup_context={'port': 8000, 'testing': True, 'demo': False, 'allow_create': True})
        with TestClient(app, base_url='http://127.0.0.1:8000', headers={'Origin': 'http://127.0.0.1:8000'}) as client:
            assert client.get('/health/live').status_code == 200
            assert client.get('/health/ready').status_code == 200
            ticket = app.state.tickets.issue(app.state.binding.workspace_id, 1)
            response = client.post('/api/v1/system/session', json={'ticket': ticket})
            assert response.status_code == 200
            body = response.json()
            assert client.get('/api/v1/system/bootstrap').status_code == 200
            headers = {'X-CSRF-Token': body['csrf_token'], 'X-Workspace-Id': body['workspace_id'], 'X-Workspace-Generation': '1'}
            assert client.patch('/api/v1/settings/profile', json={'grade': '2024'}, headers=headers).status_code == 200
            assert client.patch('/api/v1/settings/profile', json={}).status_code == 403
            assert client.get('/api/v1/rooms').status_code == 404
        engine.dispose()
        print('PASS synthetic session/bootstrap/CSRF/workspace/health')
    finally:
        os.chdir(previous)
