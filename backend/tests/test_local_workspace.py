import pytest
from sqlalchemy import select

from tests.conftest import owner_session


def test_demo_reset_replay_and_stale_generation(demo_client):
    body = owner_session(demo_client)
    headers = dict(demo_client.headers)
    headers['X-Idempotency-Key'] = 'reset-once'
    response = demo_client.post('/api/v1/system/demo/reset', json={'confirm': True}, headers=headers)
    assert response.status_code == 200, response.text
    expected = {'ok': True, 'workspace_id': body['workspace_id'], 'generation': 2, 'is_demo': True, 'replayed': False}
    assert response.json() == expected
    replay = demo_client.post('/api/v1/system/demo/reset', json={'confirm': True}, headers=headers)
    assert replay.json() == {**expected, 'replayed': True}
    demo_client.headers.pop('X-Workspace-Generation', None)
    demo_client.headers.pop('X-Workspace-Id', None)
    demo_client.headers.pop('X-CSRF-Token', None)
    conflict_headers = {key: value for key, value in headers.items() if key.lower() != 'x-workspace-generation'}
    conflict_headers['X-Workspace-Generation'] = '2'
    conflict = demo_client.post('/api/v1/system/demo/reset', json={'confirm': True}, headers=conflict_headers)
    demo_client.headers.update({'X-Workspace-Id': body['workspace_id'], 'X-Workspace-Generation': '1',
                                'X-CSRF-Token': body['csrf_token']})
    assert conflict.status_code == 409 and conflict.json()['code'] == 'MUTATION_KEY_CONFLICT', conflict.text
    headers['X-Idempotency-Key'] = 'another-reset'
    stale = demo_client.post('/api/v1/system/demo/reset', json={'confirm': True}, headers=headers)
    assert stale.status_code == 409 and stale.json()['code'] == 'WORKSPACE_STALE'
    bootstrap = demo_client.get('/api/v1/system/bootstrap').json()
    assert bootstrap['generation'] == 2


def test_demo_reset_replays_original_success_after_generation_advances(demo_client):
    body = owner_session(demo_client)
    headers = {'X-Idempotency-Key': 'reset-lost-response',
               'X-Workspace-Id': body['workspace_id'],
               'X-Workspace-Generation': '1'}
    first = demo_client.post('/api/v1/system/demo/reset', json={'confirm': True}, headers=headers)
    assert first.status_code == 200, first.text
    demo_client.headers.pop('X-Workspace-Generation', None)
    replay = demo_client.post('/api/v1/system/demo/reset', json={'confirm': True}, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json()['generation'] == 2 and replay.json()['replayed'] is True


def test_personal_reset_forbidden(client):
    owner_session(client)
    response = client.post('/api/v1/system/demo/reset', json={'confirm': True}, headers={'X-Idempotency-Key': 'reset'})
    assert response.status_code == 403 and response.json()['code'] == 'DEMO_ONLY'


@pytest.mark.parametrize('payload', [{}, {'scopes': []}, {'scopes': ['study'], 'confirm': False},
    {'scopes': ['study'], 'confirm': 1}, {'scopes': ['study', 'study'], 'confirm': True},
    {'scopes': ['other'], 'confirm': True}, {'scopes': ['study'], 'confirm': True, 'password': 'unused'}])
def test_privacy_requires_explicit_scopes(client, payload):
    owner_session(client)
    assert client.post('/api/v1/privacy/delete-request', json=payload).status_code == 422


def test_privacy_preserves_owner_and_increments_generation(client):
    owner_session(client)
    response = client.post('/api/v1/privacy/delete-request', json={'scopes': ['academics'], 'confirm': True})
    assert response.status_code == 200, response.text
    assert response.json()['generation'] == 2
    assert client.get('/api/v1/system/bootstrap').json()['generation'] == 2
    stale = client.post('/api/v1/checkins', json={'note': 'old queued data'})
    assert stale.status_code == 409


def test_existing_owner_binding_is_exact(db_session):
    from app.auth.workspace import initialize_owner
    from app.db.models import User
    binding = initialize_owner(db_session, 'personal', allow_create=True)
    assert initialize_owner(db_session, 'personal') == binding
    with pytest.raises(RuntimeError, match='BINDING'):
        initialize_owner(db_session, 'demo')
    db_session.add(User(username='second', password_hash='!'))
    db_session.commit()
    with pytest.raises(RuntimeError, match='IMPORT'):
        initialize_owner(db_session, 'personal')


def test_private_checkin_normalizes_before_fingerprint(client):
    owner_session(client)
    path = '/api/v1/checkins'
    headers = {'X-Idempotency-Key': 'private-checkin'}
    a = client.post(path, json={'note': 'private', 'share_note': True}, headers=headers)
    b = client.post(path, json={'note': 'private', 'share_note': False}, headers=headers)
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    assert a.json()['checkin']['share_note'] is False


def test_reset_durably_cleans_originals_and_eval_exports(demo_client, monkeypatch):
    import hashlib
    import json
    from pathlib import Path
    from app.core.db import SessionLocal
    from app.core.storage import storage
    from app.db.models import DocumentVersion, MutationRecord
    from app.admin.eval_candidates import export_lock, get_export_dir
    from app.system.cleanup import recover_cleanup
    owner_session(demo_client)
    directory = get_export_dir()
    directory.mkdir(parents=True, exist_ok=True)
    batch = '20261216T000000Z-abcdef123456'
    content = b'{"question":"synthetic private export"}\n'
    target = directory / ('batch-' + batch + '.jsonl')
    target.write_bytes(content)
    (directory / 'batches.json').write_text(json.dumps({batch: {'batch_id': batch,
        'filename': target.name, 'sha256': hashlib.sha256(content).hexdigest(), 'count': 1,
        'status': 'exported', 'created_at': '2026-12-16T00:00:00Z'}}), encoding='utf-8')
    with SessionLocal() as db:
        original = db.scalar(select(DocumentVersion.file_path))
    remove = storage.delete
    monkeypatch.setattr(storage, 'delete', lambda key: 'failed')
    response = demo_client.post('/api/v1/system/demo/reset', json={'confirm': True}, headers={'X-Idempotency-Key': 'durable-cleanup'})
    assert response.status_code == 200, response.text
    assert not target.exists()
    with SessionLocal() as db:
        assert db.scalar(select(MutationRecord).where(MutationRecord.action == 'system.demo.gc')) is not None
    monkeypatch.setattr(storage, 'delete', remove)
    with export_lock(directory):
        with SessionLocal() as db:
            assert recover_cleanup(db, directory) == 0
            assert db.scalar(select(MutationRecord).where(MutationRecord.action == 'system.demo.gc')) is None
    assert not storage.resolve(original).exists()
    assert (directory / 'retractions.jsonl').read_bytes() == b''


def test_demo_reset_never_opens_or_changes_personal_workspace(tmp_path, monkeypatch, client):
    import hashlib
    import sqlite3
    import sqlalchemy as sa
    from sqlalchemy.orm import sessionmaker
    from fastapi.testclient import TestClient
    from app.cli import plan_paths
    from app.core.config import settings
    from app.core.db import get_db
    from app.core.migrations import ensure_current
    from app.auth.workspace import initialize_owner
    from app.db.seed import seed_demo_data
    from app.main import create_app
    from app.auth.workspace import cookie_name
    owner_session(client)
    personal_token = client.cookies[cookie_name(client.app.state.binding.workspace_id)]
    personal_owner_id = client.app.state.binding.owner_id
    personal = plan_paths(False, data_root=tmp_path / 'workspaces', environ={})
    demo = plan_paths(True, data_root=tmp_path / 'workspaces', environ={})
    for path in (personal.root, personal.files, personal.eval, demo.root, demo.files, demo.eval):
        path.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(personal.db) as db:
        db.execute('CREATE TABLE sentinel(value TEXT)')
        db.execute("INSERT INTO sentinel VALUES('synthetic personal data')")
    (personal.files / 'original.bin').write_bytes(b'synthetic personal original')
    (personal.eval / 'private.json').write_bytes(b'{"synthetic":true}')
    def hashes():
        return {str(path.relative_to(personal.root)): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in personal.root.rglob('*') if path.is_file()}
    before = hashes()
    engine = sa.create_engine('sqlite:///' + demo.db.as_posix(), connect_args={'check_same_thread': False})
    sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(settings, 'file_storage_root', str(demo.files))
    monkeypatch.setenv('EVAL_EXPORT_DIR', str(demo.eval))
    try:
        with engine.connect() as conn:
            ensure_current(conn)
        with sessions() as db:
            binding = initialize_owner(db, 'demo', allow_create=True)
            seed_demo_data(db)
            db.commit()
        app = create_app(startup_context={'port': 8001, 'testing': True, 'demo': True})
        app.state.binding = binding
        def demo_db():
            with sessions() as db:
                yield db
        app.dependency_overrides[get_db] = demo_db
        client = TestClient(app, base_url='http://127.0.0.1:8001', headers={'Origin': 'http://127.0.0.1:8001'})
        try:
            assert binding.owner_id == personal_owner_id
            client.cookies.set(cookie_name(binding.workspace_id), personal_token, domain='127.0.0.1', path='/api/v1')
            assert client.get('/api/v1/system/bootstrap').status_code == 401
            ticket = app.state.tickets.issue(binding.workspace_id, 1)
            response = client.post('/api/v1/system/session', json={'ticket': ticket})
            assert response.status_code == 200
            body = response.json()
            headers = {'X-CSRF-Token': body['csrf_token'], 'X-Workspace-Id': body['workspace_id'],
                       'X-Workspace-Generation': '1', 'X-Idempotency-Key': 'isolated-demo-reset'}
            assert client.post('/api/v1/system/demo/reset', json={'confirm': True}, headers=headers).status_code == 200
            assert client.post('/api/v1/system/demo/reset', json={'confirm': True}, headers=headers).json()['replayed'] is True
            assert hashes() == before
        finally:
            client.close()
    finally:
        engine.dispose()

