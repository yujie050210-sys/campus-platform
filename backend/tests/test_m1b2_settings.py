"""M1-B2 synthetic settings/multischool integration tests; existing tests untouched."""
from __future__ import annotations
import base64
import json
import socket
from datetime import datetime, timezone
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import pytest
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect
from app.auth import routes as auth_routes
from app.auth.service import Actor, actor_from, hash_password, validate_session_now, token_hash
from app.core import redis_bus
from app.core.clock import FixedClock
from app.core.config import settings
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.db.models import (ChatMessage, ChatRoom, Document, DocumentChunk, DocumentVersion, Message, School,
                           User, UserLlmSetting, UserPreference, UserSession)
from app.settings import routes
from app.knowledge import service as knowledge
from app.knowledge.sources import build_source_ref
from app.community import service as chat
from app.conversations import service as conversations
from app.rag import answering
from app.rag.embedding import provider as embedding

API = '/api/v1'
PASSWORD = 'M1b2-Synthetic-Pass-2026'
KEY = 'sk-m1b2-synthetic-only-1234'
QUESTION = '学籍登记截止日前需要完成登记。'
MASTER = 'v1:' + base64.b64encode(bytes(range(32))).decode()
PROFILE_KEYS = set('username display_name department grade role school_id school_name major graduation_year school_verified_type target_track'.split())
LLM_KEYS = set('mode provider_preset base_url model_name api_key_mask key_version has_key'.split())
ROOM_KEYS = {'id', 'name', 'description', 'is_open', 'online', 'last_seq', 'room_kind', 'school_id'}
EXPORT_KEYS = set('exported_at profile plans tasks focus_sessions checkins personal_documents conversations messages course_meetings grade_attempts academic_import_batches track_targets personal_wiki_pages'.split())


@contextmanager
def _http_stub():
    state = dict(requests=[], status=200, raw=None)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            state['requests'].append(dict(path=self.path, authorization=self.headers.get('Authorization'), body=payload))
            body = state['raw'] if state['raw'] is not None else json.dumps({'choices': [{'message': {'content': '需要完成登记。[1]'}}]}).encode()
            self.send_response(state['status'])
            if 300 <= state['status'] < 400:
                self.send_header('Location', '/redirect-target')
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def do_GET(self):
            state['requests'].append(dict(path=self.path))
            self.send_response(200)
            self.end_headers()
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f'http://127.0.0.1:{server.server_address[1]}/v1'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


def _source(db, actor):
    document = Document(title='合成登记资料', scope='personal', owner_id=actor.user_id, status='active')
    db.add(document)
    db.flush()
    version = DocumentVersion(document_id=document.id, version_no=1, status='ready', file_name='synthetic.md',
                              publisher='合成测试', build_state='ready', chunk_count=1)
    db.add(version)
    db.flush()
    db.add(DocumentChunk(version_id=version.id, chunk_index=0, content=QUESTION,
                         locator_json='{"heading_path":"登记"}', embedding_json=json.dumps(embedding.embed([QUESTION])[0])))
    db.commit()
    return version.id


@pytest.fixture(autouse=True)
def reset_buses():
    auth_routes._LOGIN_THROTTLE.reset()
    auth_routes._REGISTER_THROTTLE.reset()
    redis_bus._bus_singleton = None
    routes._LLM_TEST_THROTTLE.reset()
    yield
    auth_routes._LOGIN_THROTTLE.reset()
    auth_routes._REGISTER_THROTTLE.reset()
    redis_bus._bus_singleton = None
    routes._LLM_TEST_THROTTLE.reset()


@pytest.fixture
def account(client, db_session):
    user = User(username='m1b2_synthetic', password_hash=hash_password(PASSWORD), role='student',
                display_name='合成账号', department='', grade='', school_id=3442)
    db_session.add(user)
    db_session.commit()
    response = client.post(API + '/auth/login', headers={'X-Client-Mode': 'desktop', 'Origin': 'http://testserver'},
                           json={'username': user.username, 'password': PASSWORD})
    assert response.status_code == 200, response.text
    token = response.json()['session_token']
    client.cookies.clear()
    actor = actor_from(user, db_session.scalar(select(UserSession).where(UserSession.token_hash == token_hash(token))))
    return user, actor, {'Authorization': 'Bearer ' + token}, token


@pytest.fixture
def master(monkeypatch):
    monkeypatch.setattr(settings, 'llm_key_master_secret', MASTER)


def _school(db, school_id=99001, *, kb=True, active=True):
    row = School(id=school_id, code=str(school_id), name=f'合成学校{school_id}', has_campus_kb=kb, is_active=active)
    db.add(row)
    db.commit()
    return row


def _put(client, headers, **updates):
    payload = dict(mode='byok', provider_preset='custom', base_url='https://1.1.1.1/v1', model_name='synthetic-model', api_key=KEY)
    payload.update(updates)
    return client.put(API + '/settings/llm', json=payload, headers=headers)


def _row(db, user_id):
    db.expire_all()
    return db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id == user_id))


def _document(db, actor, school_id, *, personal=False):
    version_id = _source(db, actor)
    version = db.get(DocumentVersion, version_id)
    document = db.get(Document, version.document_id)
    if not personal:
        document.scope, document.owner_id, document.school_id = 'campus', None, school_id
        version.status = 'published'
    db.commit()
    return document, version


def _send(client, headers, request_id='m1b2-send', scope='personal'):
    response = client.post(API + '/conversations', json={'scope': scope}, headers=headers)
    assert response.status_code == 200, response.text
    response = client.post(f'{API}/conversations/{response.json()["id"]}/messages',
                           json={'content': QUESTION, 'client_request_id': request_id}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()['assistant']


def _snapshot(db, assistant, provider):
    db.expire_all()
    snapshot = json.loads(db.get(Message, assistant['id']).config_snapshot_json)
    assert snapshot['provider'] == provider and snapshot['scope'] == 'personal'
    assert snapshot['top_k'] == (settings.rag_top_k if provider else None)
    assert snapshot['candidate_k'] == (settings.rag_candidate_k if provider else None)
    assert 'chunk_target' not in snapshot and 'base_url' not in snapshot
    assert assistant['config_summary'] == {k: v for k, v in snapshot.items() if k != 'snapshot_version'}


def test_c1_actor_default_and_effective_school():
    from app.auth.service import Actor, effective_school_id
    actor = Actor(1, 'student', 1, 'active', 'synthetic', '合成', '', '')
    assert actor.school_id is None and effective_school_id(actor) == 3442
    actor.school_id = 4000
    assert effective_school_id(actor) == 4000


def test_c1_actor_construction_and_session(account, db_session):
    user, actor, _, token = account
    from app.db.seed import _actor
    assert actor.school_id == _actor(user).school_id == 3442
    assert validate_session_now(db_session, token_hash(token)).school_id == 3442


def test_c1_schools_search_limit_active_auth(client, account, db_session):
    _, _, headers, _ = account
    for index in range(55):
        _school(db_session, 99000 + index, active=index != 0)
    response = client.get(API + '/schools?q=合成学校&limit=100', headers=headers)
    assert response.status_code == 200 and len(response.json()['items']) == 50
    assert all(set(item) == {'id', 'name', 'province', 'city', 'has_campus_kb'} for item in response.json()['items'])
    assert 99000 not in {item['id'] for item in response.json()['items']}
    assert len(client.get(API + '/schools?q=99054', headers=headers).json()['items']) == 1
    for value in ('0', '-1', 'bad'):
        assert client.get(API + '/schools?limit=' + value, headers=headers).status_code == 422
    assert client.get(API + '/schools').status_code == 401


def test_c1_profile_change_same_school_and_validation(client, account, db_session):
    user, _, headers, _ = account
    _school(db_session)
    _school(db_session, 99002, active=False)
    user.school_verified_type = 'verified'
    db_session.commit()
    assert set(client.get(API + '/settings/profile', headers=headers).json()) == PROFILE_KEYS
    result = client.patch(API + '/settings/profile', json={'major': '合成专业', 'graduation_year': None}, headers=headers)
    assert result.status_code == 200 and result.json()['school_verified_type'] == 'verified'
    db_session.refresh(user)
    assert user.school_changed_at is None
    result = client.patch(API + '/settings/profile', json={'school_id': 99001, 'graduation_year': None, 'target_track': 'cert'}, headers=headers)
    assert result.status_code == 422
    db_session.refresh(user)
    assert user.school_id == 3442 and user.school_changed_at is None and user.school_verified_type == 'verified'
    assert user.major == '合成专业' and user.target_track == ''
    for value in (3442, 99001, 99999999, 99002):
        result = client.patch(API + '/settings/profile', json={'school_id': value}, headers=headers)
        assert result.status_code == 422 and result.json()['detail'][0]['type'] == 'extra_forbidden'
    for payload in ({'username': 'bad'}, {'role': 'admin'}, {'password': 'x'}, {'display_name': ''},
                    {'display_name': 'x' * 65}, {'major': 'x' * 65}, {'grade': 'x' * 17},
                    {'department': 'x' * 65}, {'graduation_year': 2101}, {'target_track': 'bad'}, {'school_id': None}):
        assert client.patch(API + '/settings/profile', json=payload, headers=headers).status_code == 422


def test_c2_preferences_lazy_commit_full_patch_and_version(client, account, db_session):
    user, _, headers, _ = account
    assert db_session.scalar(select(UserPreference).where(UserPreference.user_id == user.id)) is None
    result = client.get(API + '/settings/preferences', headers=headers)
    assert result.status_code == 200 and set(result.json()) == set(routes.PREFERENCE_FIELDS) | {'version'}
    with SessionLocal() as other:
        assert other.scalar(select(UserPreference).where(UserPreference.user_id == user.id)) is not None
    before = result.json()['version']
    payload = dict(current_term='2026-2027-1', term_start_monday='2026-09-07', gpa_scale='5.0',
                   custom_period_times_json=[dict(section_no=1, start_time='08:00', end_time='08:45')],
                   weekly_focus_target_minutes=10080, pomodoro_minutes=1440, short_break_minutes=1,
                   long_break_minutes=1440, auto_start_break=True, sound_enabled=False, default_task_minutes=1,
                   conflict_alert_enabled=False, theme_mode='dark', ui_density='compact', notify_before_class_minutes=0,
                   notify_ddl_enabled=False, default_rag_scope='all', web_search_policy='always', answer_style='detailed')
    result = client.patch(API + '/settings/preferences', json=payload, headers=headers)
    assert result.status_code == 200 and result.json() == {**payload, 'version': before + 1}
    result = client.patch(API + '/settings/preferences', json={'gpa_scale': '4.0', 'term_start_monday': None}, headers=headers)
    assert result.status_code == 200 and result.json()['version'] == before + 2
    assert result.json()['theme_mode'] == 'dark'
    assert client.get(API + '/settings/preferences', headers=headers).json() == result.json()


def test_c2_preferences_invalid_ranges_and_shapes(client, account):
    headers = account[2]
    invalid = [dict(gpa_scale=4.0), dict(gpa_scale='3.0'), dict(theme_mode='bad'), dict(ui_density='bad'),
               dict(default_rag_scope='study'), dict(web_search_policy='bad'), dict(answer_style='bad'),
               dict(weekly_focus_target_minutes=0), dict(weekly_focus_target_minutes=10081),
               dict(notify_before_class_minutes=-1), dict(notify_before_class_minutes=121),
               dict(current_term='x' * 33), dict(term_start_monday='2026-99-99'), dict(version=3),
               dict(custom_period_times_json='[]'), dict(custom_period_times_json=[{}]),
               dict(custom_period_times_json=[dict(section_no=1, start_time='09:00', end_time='08:00')]),
               dict(custom_period_times_json=[dict(section_no=17, start_time='08:00', end_time='09:00')]),
               dict(custom_period_times_json=[dict(section_no=1, start_time='25:00', end_time='26:00')]),
               dict(custom_period_times_json=[dict(section_no=1, start_time='08:00', end_time='09:00')] * 17)]
    for field in ('pomodoro_minutes', 'short_break_minutes', 'long_break_minutes', 'default_task_minutes'):
        invalid.extend(({field: 0}, {field: 1441}, {field: 1.5}))
    for payload in invalid:
        assert client.patch(API + '/settings/preferences', json=payload, headers=headers).status_code == 422, payload


def test_c3_llm_encrypt_preserve_clear_delete(client, account, db_session, master):
    user, _, headers, _ = account
    default = client.get(API + '/settings/llm', headers=headers).json()
    assert set(default) == LLM_KEYS and default['mode'] == 'mock' and not default['has_key']
    result = _put(client, headers)
    assert result.status_code == 200 and set(result.json()) == LLM_KEYS and result.json()['has_key']
    assert KEY not in result.text
    row = _row(db_session, user.id)
    old = row.api_key_ciphertext, row.api_key_nonce, row.key_version
    assert old[0] != KEY and old[1] and decrypt_secret(*old) == KEY
    result = client.put(API + '/settings/llm', headers=headers, json=dict(mode='byok', model_name='changed'))
    assert result.status_code == 200
    row = _row(db_session, user.id)
    assert (row.api_key_ciphertext, row.api_key_nonce, row.key_version) == old
    assert _put(client, headers, mode='mock').status_code == 200
    row = _row(db_session, user.id)
    assert row.api_key_ciphertext == row.api_key_nonce == row.api_key_mask == ''
    assert _put(client, headers).status_code == 200
    assert client.delete(API + '/settings/llm', headers=headers).json() == {'ok': True}
    assert _row(db_session, user.id) is None
    assert client.get(API + '/settings/llm', headers=headers).json() == default


def test_c3_missing_blank_key_master_and_column_limits(client, account, db_session, monkeypatch):
    user, _, headers, _ = account
    for payload, code in [(dict(mode='byok', provider_preset='custom', base_url='https://1.1.1.1', model_name='m'), 'API_KEY_REQUIRED'),
                          (dict(mode='byok', provider_preset='custom', base_url='https://1.1.1.1', model_name='m', api_key='  '), 'INVALID_API_KEY')]:
        result = client.put(API + '/settings/llm', headers=headers, json=payload)
        assert result.status_code == 422 and result.json()['code'] == code
    for master_value in ('', 'v1:invalid'):
        monkeypatch.setattr(settings, 'llm_key_master_secret', master_value)
        result = _put(client, headers)
        assert result.status_code == 503 and result.json()['code'] == 'LLM_KEY_MASTER_MISSING'
        assert _row(db_session, user.id) is None and KEY not in result.text
    for update in (dict(mode='bad'), dict(provider_preset='bad'), dict(base_url='http://1.1.1.1'),
                   dict(mode='mock', provider_preset='bad'),
                   dict(base_url='https://127.0.0.1'), dict(base_url='https://1.1.1.1/' + 'x' * 300),
                   dict(model_name='x' * 121), dict(provider_preset='x' * 33), dict(model_name=' ')):
        assert _put(client, headers, **update).status_code == 422, update


def test_c3_local_gateway_hosts_ports_and_clears_cipher(client, account, db_session, master):
    user, _, headers, _ = account
    assert _put(client, headers).status_code == 200
    for target in ('http://127.0.0.1:11434/v1', 'http://localhost:11434', 'https://[::1]:1234'):
        result = _put(client, headers, mode='local_gateway', provider_preset='ollama', base_url=target)
        assert result.status_code == 200 and not result.json()['has_key']
        row = _row(db_session, user.id)
        assert row.api_key_ciphertext == row.api_key_nonce == row.api_key_mask == ''
    for target in ('http://127.0.0.2:11434', 'https://1.1.1.1:443', 'http://localhost', 'http://127.0.0.1:bad'):
        assert _put(client, headers, mode='local_gateway', provider_preset='ollama', base_url=target).status_code == 422


def test_c4_mock_local_no_network_and_form_not_saved(client, account, monkeypatch, db_session):
    user, _, headers, _ = account
    calls = []
    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError('network forbidden')
    monkeypatch.setattr(socket, 'getaddrinfo', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    monkeypatch.setattr(routes, 'safe_opener', forbidden)
    result = client.post(API + '/settings/llm/test', headers=headers)
    assert result.status_code == 200 and result.json() == {'ok': True, 'model': 'mock-extractive-v1'}
    result = client.post(API + '/settings/llm/test', headers=headers,
                         json=dict(mode='local_gateway', base_url='http://127.0.0.1:11434'))
    assert result.status_code == 200 and result.json() == dict(ok=True, mode='local_gateway', client_check_required=True)
    assert calls == [] and _row(db_session, user.id) is None


def test_c4_byok_transport_redirect_timeout_payload_and_failures(client, account, monkeypatch):
    headers = account[2]
    original_validator = routes.validate_outbound_url
    def validate(url, **kwargs):
        return original_validator(url, allow_loopback=True)
    monkeypatch.setattr(routes, 'validate_outbound_url', validate)
    original_opener = routes.safe_opener
    timeouts = []
    class Observe:
        def open(self, request, timeout):
            timeouts.append(timeout)
            return original_opener().open(request, timeout=timeout)
    monkeypatch.setattr(routes, 'safe_opener', Observe)
    with _http_stub() as (state, base_url):
        state['raw'] = b'{"model":"upstream-model"}'
        payload = dict(mode='byok', base_url=base_url, model_name='form-model', api_key=KEY)
        result = client.post(API + '/settings/llm/test', headers=headers, json=payload)
        assert result.status_code == 200 and result.json() == dict(ok=True, model='upstream-model')
        request = state['requests'][0]
        assert request['authorization'] == 'Bearer ' + KEY
        assert request['body']['max_tokens'] == 1 and request['body']['model'] == 'form-model'
        assert KEY not in json.dumps(request['body']) and timeouts == [5.0]
        for status in (302, 401, 500):
            state['status'], state['raw'] = status, b'upstream-secret-body'
            result = client.post(API + '/settings/llm/test', headers=headers, json=payload)
            assert result.status_code == 200 and result.json() == dict(ok=False, code='UPSTREAM_REJECTED')
            assert KEY not in result.text and 'upstream-secret-body' not in result.text
        assert len(state['requests']) == 4 and all(r['path'] == '/v1/chat/completions' for r in state['requests'])
    monkeypatch.setattr(routes, 'validate_outbound_url', original_validator)
    result = client.post(API + '/settings/llm/test', headers=headers, json=dict(mode='byok', base_url='https://127.0.0.1', api_key=KEY))
    assert result.status_code == 200 and result.json()['code'] == 'SSRF_BLOCKED'
    result = client.post(API + '/settings/llm/test', headers=headers, json=dict(mode='byok', base_url='https://1.1.1.1'))
    assert result.status_code == 200 and result.json()['code'] == 'API_KEY_MISSING'
    from urllib.error import URLError
    class Unreachable:
        def open(self, *args, **kwargs):
            raise URLError('synthetic-secret-error')
    monkeypatch.setattr(routes, 'safe_opener', Unreachable)
    result = client.post(API + '/settings/llm/test', headers=headers, json=dict(mode='byok', base_url='https://1.1.1.1', api_key=KEY))
    assert result.status_code == 200 and result.json() == dict(ok=False, code='UPSTREAM_UNREACHABLE')


def test_c4_saved_key_missing_master_and_fixed_window(client, account, master, monkeypatch):
    headers = account[2]
    assert _put(client, headers).status_code == 200
    monkeypatch.setattr(settings, 'llm_key_master_secret', '')
    result = client.post(API + '/settings/llm/test', headers=headers)
    assert result.status_code == 503 and result.json()['code'] == 'LLM_KEY_MASTER_MISSING'
    routes._LLM_TEST_THROTTLE.reset()
    fixed = FixedClock(datetime(2026, 11, 22, tzinfo=timezone.utc))
    monkeypatch.setattr(routes, 'clock', fixed)
    for _ in range(10):
        assert client.post(API + '/settings/llm/test', headers=headers, json={'mode': 'mock'}).status_code == 200
    result = client.post(API + '/settings/llm/test', headers=headers, json={'mode': 'mock'})
    assert result.status_code == 429 and result.json()['code'] == 'RATE_LIMITED'
    fixed.advance(seconds=60)
    assert client.post(API + '/settings/llm/test', headers=headers, json={'mode': 'mock'}).status_code == 200


def test_c5_unavailable_inactive_missing_school_and_conversation(client, account, db_session):
    user, actor, headers, _ = account
    school = _school(db_session, kb=False)
    user.school_id = school.id
    db_session.commit()
    for inactive in (False, True):
        school.has_campus_kb, school.is_active = inactive, not inactive
        db_session.commit()
        actor.school_id = school.id
        snapshot = knowledge.resolve_access(actor, db_session, 'campus')
        assert snapshot['school_kb_unavailable'] and snapshot['usable_version_ids'] == []
        assert len(snapshot) == 8 and knowledge.list_library(actor, db_session, 'campus') == []
        assistant = _send(client, headers, request_id=f'unavailable-{inactive}', scope='campus')
        assert assistant['answer_status'] == 'refused' and assistant['reason_code'] == 'SCHOOL_KB_UNAVAILABLE'
    actor.school_id = 99999999
    assert knowledge.resolve_access(actor, db_session, 'campus')['school_kb_unavailable']
    assert knowledge.list_library(actor, db_session, 'campus') == []


def test_c5_cross_school_null_admin_and_personal(client, account, db_session):
    _, actor, _, _ = account
    _school(db_session)
    own, own_v = _document(db_session, actor, 3442)
    other, other_v = _document(db_session, actor, 99001)
    legacy, legacy_v = _document(db_session, actor, None)
    personal, personal_v = _document(db_session, actor, None, personal=True)
    for role in ('student', 'admin'):
        actor.role = role
        assert knowledge.resolve_access(actor, db_session, 'campus')['usable_version_ids'] == [own_v.id]
        assert [d['id'] for d in knowledge.list_library(actor, db_session, 'campus')] == [own.id]
        for doc, version in ((other, other_v), (legacy, legacy_v)):
            with pytest.raises(AppError) as missing:
                knowledge.get_reader_document(actor, db_session, doc.id)
            assert missing.value.status_code == 404
            with pytest.raises(AppError) as missing:
                build_source_ref(actor, db_session, 'knowledge_version', version.id)
            assert missing.value.status_code == 404
    assert knowledge.resolve_access(actor, db_session, 'personal')['usable_version_ids'] == [personal_v.id]
    assert {d['id'] for d in knowledge.list_library(actor, db_session, 'personal')} == {personal.id}


def test_c5_ingest_cross_school_hash_and_append_preserves_school(client, account, db_session):
    _, actor, _, _ = account
    actor.role = 'admin'
    _school(db_session)
    args = dict(filename='synthetic.txt', content=b'synthetic content only', title='synthetic', category='test',
                scope='campus', document_id=None, publisher='synthetic', source_url='', published_at=None,
                effective_at=None, expires_at=None, departments=[], grades=[])
    first = knowledge.ingest_document(actor, db_session, **args)
    db_session.commit()
    actor.school_id = 99001
    second = knowledge.ingest_document(actor, db_session, **args)
    db_session.commit()
    docs = db_session.scalars(select(Document).order_by(Document.id)).all()
    assert len(docs) == 2 and [d.school_id for d in docs] == [3442, 99001]
    with pytest.raises(AppError) as caught:
        knowledge.ingest_document(actor, db_session, **args)
    assert caught.value.status_code == 409
    db_session.rollback()
    with pytest.raises(AppError) as missing:
        knowledge.ingest_document(actor, db_session, **{**args, 'document_id': docs[0].id, 'content': b'new synthetic version'})
    assert missing.value.status_code == 404
    actor.school_id = 3442
    knowledge.ingest_document(actor, db_session, **{**args, 'document_id': docs[0].id, 'content': b'new synthetic version'})
    db_session.commit()
    db_session.refresh(docs[0])
    assert docs[0].school_id == 3442


def test_c6_rooms_cross_school_http_ws_and_null(client, account, db_session):
    user, _, headers, token = account
    _school(db_session)
    other = ChatRoom(name='other', school_id=99001)
    legacy = ChatRoom(name='Synthetic', description='readonly', school_id=None)
    db_session.add_all([other, legacy])
    db_session.flush()
    message = ChatMessage(room_id=other.id, sender_id=user.id, client_message_id='synthetic-other', content='synthetic')
    db_session.add(message)
    db_session.commit()
    for path, method, payload in [(f'/rooms/{other.id}/messages', 'GET', None),
                                  (f'/rooms/{other.id}/events', 'GET', None),
                                  (f'/rooms/{other.id}/messages', 'POST', dict(text='hello', client_message_id='cross-room')),
                                  (f'/chat/messages/{message.id}/report', 'POST', dict(reason='synthetic'))]:
        response = client.request(method, API + path, json=payload, headers=headers)
        assert response.status_code == 404
    with client.websocket_connect(f'/ws?room_id={other.id}') as connection:
        connection.send_json(dict(type='auth', token=token))
        with pytest.raises(WebSocketDisconnect) as caught:
            connection.receive_json()
        assert caught.value.code == 4004
    assert client.get(f'{API}/rooms/{legacy.id}/messages', headers=headers).status_code == 404
    assert client.get(f'{API}/rooms/{legacy.id}/events', headers=headers).status_code == 404
    assert client.post(f'{API}/rooms/{legacy.id}/messages', headers=headers,
                       json=dict(text='hello', client_message_id='legacy-message')).status_code == 404
    with client.websocket_connect(f'/ws?room_id={legacy.id}') as connection:
        connection.send_json(dict(type='auth', token=token))
        with pytest.raises(WebSocketDisconnect) as caught:
            connection.receive_json()
        assert caught.value.code == 4004
    result = client.get(API + '/rooms', headers=headers).json()['items']
    assert len(result) == 4 and legacy.id not in [r['id'] for r in result]
    assert all(set(r) == ROOM_KEYS for r in result)


def test_c6_default_claim_commit_and_synthetic_readonly(client, account, db_session):
    headers = account[2]
    synthetic = ChatRoom(name='Synthetic', description='readonly')
    db_session.add(synthetic)
    db_session.commit()
    before = (synthetic.id, synthetic.name, synthetic.description, synthetic.school_id, synthetic.room_kind)
    assert client.get(API + '/rooms', headers=headers).status_code == 200
    db_session.refresh(synthetic)
    assert (synthetic.id, synthetic.name, synthetic.description, synthetic.school_id, synthetic.room_kind) == before
    assert db_session.scalar(select(func.count()).select_from(ChatRoom)) == 5
    default = ChatRoom(name='学习交流室', description='重庆文理学院学生的学习讨论室（演示环境）')
    db_session.add(default)
    db_session.commit()
    assert client.get(API + '/rooms', headers=headers).status_code == 200
    with SessionLocal() as other:
        assert other.get(ChatRoom, default.id).school_id is None
        assert other.get(ChatRoom, synthetic.id).school_id is None
        assert other.scalar(select(func.count()).select_from(ChatRoom)) == 6


def test_c6_new_rooms_other_school_existing_and_filter(client, account, db_session):
    user, _, headers, _ = account
    _school(db_session)
    result = client.get(API + '/rooms', headers=headers)
    assert result.status_code == 200 and len(result.json()['items']) == 4
    first = next(r['id'] for r in result.json()['items'] if r['room_kind'] == 'campus')
    with SessionLocal() as other:
        row = other.get(ChatRoom, first)
        assert row.school_id == 3442 and row.room_kind == 'campus'
    assert client.patch(API + '/settings/profile', headers=headers, json={'school_id': 99001}).status_code == 422
    user.school_id = 99001
    db_session.commit()
    result = client.get(API + '/rooms', headers=headers)
    assert result.status_code == 200 and len(result.json()['items']) == 4
    second = next(r['id'] for r in result.json()['items'] if r['room_kind'] == 'campus')
    assert first != second and set(result.json()['items'][0]) == ROOM_KEYS
    with SessionLocal() as other:
        assert other.get(ChatRoom, second).school_id == 99001
        assert other.get(ChatRoom, second).room_kind == 'campus'


def test_c7_user_mock_overrides_global_local(client, account, db_session, monkeypatch):
    _, actor, headers, _ = account
    _source(db_session, actor)
    assert _put(client, headers, mode='mock').status_code == 200
    monkeypatch.setattr(settings, 'model_provider', 'local')
    monkeypatch.setattr(settings, 'llm_base_url', 'invalid')
    assistant = _send(client, headers)
    assert assistant['answer_status'] == 'answered' and '根据你上传' in assistant['content']
    _snapshot(db_session, assistant, 'mock')
    assert answering.build_answer(QUESTION, [], 'personal', answering.MockLLMProvider())['reason_code'] == 'NO_EVIDENCE'
    assert answering.build_answer(QUESTION, [{'text': '  '}], 'personal')['reason_code'] == 'NO_EVIDENCE'


def test_c7_byok_stub_authorization_model_and_body_secret_absent(client, account, db_session, master):
    user, actor, headers, _ = account
    _source(db_session, actor)
    assert settings.model_provider == 'mock'
    assert _put(client, headers).status_code == 200
    with _http_stub() as (state, base_url):
        row = _row(db_session, user.id)
        row.base_url = base_url  # Synthetic transport fixture only; public URL validation tested at PUT.
        db_session.commit()
        assistant = _send(client, headers)
        assert assistant['answer_status'] == 'answered' and len(state['requests']) == 1
        request = state['requests'][0]
        assert request['authorization'] == 'Bearer ' + KEY
        assert request['body']['model'] == 'synthetic-model'
        assert KEY not in json.dumps(request['body'])
    _snapshot(db_session, assistant, 'byok')


def test_c7_no_row_global_fallback_and_cancel_snapshot(client, account, db_session, monkeypatch):
    _, actor, headers, _ = account
    _source(db_session, actor)
    with _http_stub() as (state, base_url):
        monkeypatch.setattr(settings, 'model_provider', 'local')
        monkeypatch.setattr(settings, 'llm_base_url', base_url)
        assistant = _send(client, headers)
        assert assistant['answer_status'] == 'answered' and len(state['requests']) == 1
    _snapshot(db_session, assistant, 'local')
    assert _put(client, headers, mode='local_gateway', provider_preset='ollama', base_url='http://localhost:11434').status_code == 200
    created = client.post(API + '/conversations', headers=headers, json={'scope': 'personal'}).json()
    result = client.post(f'{API}/conversations/{created["id"]}/messages/cancel', headers=headers, json={'request_id': 'cancel-synthetic'})
    assert result.status_code == 200
    _snapshot(db_session, result.json()['assistant'], None)


def test_c7_local_gateway_refused_study_early_and_snapshot(client, account, db_session):
    headers = account[2]
    assert _put(client, headers, mode='local_gateway', provider_preset='ollama', base_url='http://localhost:11434').status_code == 200
    assistant = _send(client, headers)
    assert assistant['answer_status'] == 'refused' and assistant['reason_code'] == 'LOCAL_GATEWAY_REQUIRES_DESKTOP'
    _snapshot(db_session, assistant, None)
    db_session.expire_all()
    assert json.loads(db_session.get(Message, assistant['id']).query_snapshot_json) == {}
    assistant = _send(client, headers, scope='study', request_id='study-synthetic')
    assert assistant['answer_status'] == 'answered' and assistant['reason_code'] == 'STUDY_SUMMARY'


def test_c7_missing_master_corrupt_cipher_messages_and_no_evidence(client, account, db_session, master, monkeypatch):
    user, actor, headers, _ = account
    _source(db_session, actor)
    assert _put(client, headers).status_code == 200
    monkeypatch.setattr(settings, 'llm_key_master_secret', '')
    assistant = _send(client, headers, request_id='missing-master')
    assert assistant['answer_status'] == 'error' and assistant['reason_code'] == 'LLM_KEY_MASTER_MISSING'
    monkeypatch.setattr(settings, 'llm_key_master_secret', MASTER)
    row = _row(db_session, user.id)
    row.api_key_ciphertext = 'corrupt-synthetic-cipher'
    db_session.commit()
    assistant = _send(client, headers, request_id='corrupt-cipher')
    assert assistant['answer_status'] == 'error' and assistant['reason_code'] == 'LLM_KEY_DECRYPT_FAILED'
    monkeypatch.setattr(conversations.retrieval, 'retrieve', lambda *args: [])
    assistant = _send(client, headers, request_id='no-evidence')
    assert assistant['answer_status'] == 'refused' and assistant['reason_code'] == 'NO_EVIDENCE'


def test_c8_export_keys_and_conversation_delete_hard_deletes_key(client, account, db_session, master):
    user, _, headers, _ = account
    assert _put(client, headers).status_code == 200
    exported = client.get(API + '/privacy/export', headers=headers)
    assert exported.status_code == 200 and set(exported.json()) == EXPORT_KEYS
    assert KEY not in exported.text
    for key in ('api_key_ciphertext', 'api_key_nonce', 'session_token'):
        assert key not in exported.text
    assert _row(db_session, user.id) is not None
    response = client.post(API + '/privacy/delete-request', headers=headers,
                           json=dict(password=PASSWORD, scopes=['conversations'], confirm=True))
    assert response.status_code == 200 and set(response.json()['removed']) == {'conversations'}
    assert _row(db_session, user.id) is None
