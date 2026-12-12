"""M1-B1 synthetic security contracts; no real Redis or outbound network."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import queue
import threading

import pytest


@pytest.fixture(autouse=True)
def isolated_buses():
    from app.core import redis_bus
    from app.auth import routes
    redis_bus._bus_singleton = None
    routes._LOGIN_THROTTLE.reset()
    routes._REGISTER_THROTTLE.reset()
    yield
    redis_bus._bus_singleton = None
    routes._LOGIN_THROTTLE.reset()
    routes._REGISTER_THROTTLE.reset()


class FakePubSub:
    def __init__(self):
        self.messages = queue.Queue()
        self.channels = []
        self.closed = False

    def subscribe(self, channel):
        self.channels.append(channel)

    def get_message(self, timeout=None):
        try:
            return self.messages.get(timeout=timeout)
        except queue.Empty:
            return None

    def listen(self):
        while True:
            item = self.messages.get(timeout=3)
            if item is None:
                return
            yield item

    def close(self):
        self.closed = True
        self.messages.put(None)


class FakeRedis:
    """Only the Redis protocol the production adapter actually calls."""
    def __init__(self, decode_responses=False):
        self.hashes = {}
        self.calls = []
        self.ttls = {}
        self.published = []
        self.subscriptions = []
        self.closed = False
        self.decode_responses = decode_responses

    def _response(self, value):
        return value if self.decode_responses or value is None else value.encode()

    def hgetall(self, name):
        self.calls.append(('hgetall', name))
        return {self._response(key): self._response(value)
                for key, value in self.hashes.get(name, {}).items()}

    def hset(self, name, *, mapping):
        self.calls.append(('hset', name, dict(mapping)))
        self.hashes.setdefault(name, {}).update(mapping)
        return len(mapping)

    def hincrby(self, name, field, amount):
        self.calls.append(('hincrby', name, field, amount))
        bucket = self.hashes.setdefault(name, {})
        count = int(bucket.get(field, '0')) + amount
        bucket[field] = str(count)
        return count

    def hget(self, name, field):
        self.calls.append(('hget', name, field))
        return self._response(self.hashes.get(name, {}).get(field))

    def pexpire(self, name, ttl):
        self.calls.append(('pexpire', name, ttl))
        self.ttls[name] = ttl

    def scan_iter(self, *, match):
        import fnmatch
        self.calls.append(('scan_iter', match))
        return iter([name for name in list(self.hashes) if fnmatch.fnmatchcase(name, match)])

    def delete(self, name):
        self.calls.append(('delete', name))
        self.hashes.pop(name, None)
        self.ttls.pop(name, None)

    def publish(self, channel, data):
        self.published.append((channel, data))
        return 2

    def pubsub(self):
        value = FakePubSub()
        self.subscriptions.append(value)
        return value

    def close(self):
        self.closed = True


def test_crypto_roundtrip():
    from app.core import crypto
    from app.core.config import settings
    old = settings.llm_key_master_secret
    try:
        settings.llm_key_master_secret = 'v1:' + base64.b64encode(b'a' * 32).decode()
        ciphertext, nonce, version = crypto.encrypt_secret('synthetic-key-1234')
        assert crypto.decrypt_secret(ciphertext, nonce, version) == 'synthetic-key-1234'
        assert len(base64.b64decode(nonce)) == 12 and version == 1
    finally:
        settings.llm_key_master_secret = old


def test_ssrf_https_loopback_requires_explicit_allow():
    from app.core.ssrf import validate_outbound_url
    with pytest.raises(ValueError):
        validate_outbound_url('https://127.0.0.1')
    assert validate_outbound_url('https://127.0.0.1', allow_loopback=True) == 'https://127.0.0.1'


def test_storage_bucket_and_unique_key(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.core.storage import storage
    monkeypatch.setattr(settings, 'file_storage_root', str(tmp_path))
    first = storage.put_bytes(b'synthetic', suffix='.txt')
    second = storage.put_bytes(b'synthetic', suffix='.txt')
    assert first.startswith(hashlib.sha256(b'synthetic').hexdigest()[:2] + '/')
    assert first != second
    with storage.open_stream(first) as stream:
        assert stream.read() == b'synthetic'


def test_memory_capacity_does_not_reenter_lock():
    from app.core.redis_bus import MemoryBus
    bus = MemoryBus(capacity=3)
    completed = threading.Event()
    def fill():
        for index in range(28):
            bus.window_hit(('ip', str(index)), window_seconds=60, now=100)
        completed.set()
    worker = threading.Thread(target=fill, daemon=True)
    worker.start()
    assert completed.wait(2), 'capacity + 25 must not deadlock'
    assert bus.tracked_keys() == 3


def test_config_desktop_defaults(monkeypatch):
    from app.core.config import Settings
    monkeypatch.delenv('DESKTOP_ORIGINS', raising=False)
    config = Settings(_env_file=None)
    assert config.desktop_origins_list == ['http://tauri.localhost', 'https://tauri.localhost']


def test_crypto_rotation_random_nonce_and_base64_columns(monkeypatch):
    from app.core import crypto
    from app.core.config import settings
    first_key = base64.b64encode(b'1' * 32).decode()
    second_key = base64.b64encode(b'2' * 32).decode()
    monkeypatch.setattr(settings, 'llm_key_master_secret', 'v1:' + first_key)
    old = crypto.encrypt_secret('sk-synthetic-abcdef')
    repeated = crypto.encrypt_secret('sk-synthetic-abcdef')
    assert old[:2] != repeated[:2]
    monkeypatch.setattr(settings, 'llm_key_master_secret', f'v1:{first_key},v2:{second_key}')
    assert crypto.decrypt_secret(*old) == 'sk-synthetic-abcdef'
    new = crypto.encrypt_secret('sk-new-synthetic-key')
    assert new[2] == 2 and crypto.decrypt_secret(*new) == 'sk-new-synthetic-key'
    for value in (*old[:2], *new[:2]):
        assert isinstance(value, str) and base64.b64decode(value, validate=True)


def test_crypto_rejects_missing_malformed_and_wrong_size_keys(monkeypatch):
    from app.core import crypto
    from app.core.config import settings
    from app.core.errors import AppError
    valid = base64.b64encode(b'k' * 32).decode()
    for value in ('', 'x1:' + valid, 'v１:' + valid, 'v1:not-base64', 'v1:' + base64.b64encode(b'short').decode(), f'v1:{valid},v1:{valid}'):
        monkeypatch.setattr(settings, 'llm_key_master_secret', value)
        with pytest.raises(AppError) as exc:
            crypto.encrypt_secret('synthetic-plaintext')
        assert (exc.value.code, exc.value.status_code) == ('LLM_KEY_MASTER_MISSING', 503)
    monkeypatch.setattr(settings, 'llm_key_master_secret', 'v1:' + valid)
    with pytest.raises(AppError) as exc:
        crypto.decrypt_secret('anything', 'anything', 2)
    assert (exc.value.code, exc.value.status_code) == ('LLM_KEY_MASTER_MISSING', 503)


def test_crypto_tampered_cipher_nonce_aad_are_generic_failures(monkeypatch):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from app.core import crypto
    from app.core.config import settings
    from app.core.errors import AppError
    key = b'k' * 32
    monkeypatch.setattr(settings, 'llm_key_master_secret', 'v1:' + base64.b64encode(key).decode())
    ciphertext, nonce, version = crypto.encrypt_secret('private-synthetic-secret')
    def flip(value):
        raw = bytearray(base64.b64decode(value))
        raw[0] ^= 1
        return base64.b64encode(raw).decode()
    wrong_aad = base64.b64encode(AESGCM(key).encrypt(base64.b64decode(nonce), b'synthetic', b'wrong-aad')).decode()
    for ct, iv in ((flip(ciphertext), nonce), (ciphertext, flip(nonce)), (wrong_aad, nonce), ('!!!', nonce)):
        with pytest.raises(AppError) as exc:
            crypto.decrypt_secret(ct, iv, version)
        assert (exc.value.code, exc.value.status_code) == ('LLM_KEY_DECRYPT_FAILED', 503)
        assert exc.value.message == '密钥解密失败'
    assert all(crypto.mask_secret('x' * size) == '****' for size in range(9))
    assert crypto.mask_secret('sk-123456789') == 'sk-****6789'


def test_ssrf_address_matrix_and_alias():
    from app.core.ssrf import validate_outbound_url as validate
    for target in ('https://8.8.8.8/', 'https://[::ffff:8.8.8.8]/'):
        assert validate(target) == target.rstrip('/')
    for host in ('127.0.0.1', '127.0.0.2', '[::1]', 'localhost', '[::ffff:127.0.0.1]', '[0:0:0:0:0:0:0:1]'):
        target = f'http://{host}/'
        with pytest.raises(ValueError):
            validate(target)
        assert validate(target, allow_loopback=True) == target.rstrip('/')
        assert validate(target, allow_local_ollama=True) == target.rstrip('/')
    for host in ('10.0.0.1', '192.168.1.1', '169.254.169.254', '100.64.0.1', '[fc00::1]', '[fe80::1]', '0.0.0.0', '224.0.0.1'):
        for scheme in ('http', 'https'):
            with pytest.raises(ValueError):
                validate(f'{scheme}://{host}/', allow_loopback=True)
    for allow in (False, True):
        with pytest.raises(ValueError):
            validate('http://[::ffff:8.8.8.8]/', allow_loopback=allow)
    with pytest.raises(ValueError):
        validate('https://8.8.8.8', allow_loopback=True, allow_local_ollama=False)


def test_ssrf_ports_userinfo_and_dns_all_records(monkeypatch):
    from app.core import ssrf
    for target in ('https://8.8.8.8:bad/x', 'https://8.8.8.8:99999', 'https://8.8.8.8:0',
                   'https://host:/', 'https://8.8.8.8:/x', 'https://8.8.8.8:?q',
                   'https://user:pass@8.8.8.8', 'ftp://8.8.8.8', 'http://8.8.8.8'):
        with pytest.raises(ValueError):
            ssrf.validate_outbound_url(target)
    records = [(2, 1, 6, '', ('8.8.8.8', 0)), (2, 1, 6, '', ('10.0.0.1', 0))]
    monkeypatch.setattr(ssrf.socket, 'getaddrinfo', lambda *args: records)
    with pytest.raises(ValueError, match='blocked address'):
        ssrf.validate_outbound_url('https://synthetic.invalid')
    monkeypatch.setattr(ssrf.socket, 'getaddrinfo', lambda *args: records[:1])
    assert ssrf.validate_outbound_url('https://synthetic.invalid/') == 'https://synthetic.invalid'
    def fail(*args):
        raise OSError('synthetic DNS failure')
    monkeypatch.setattr(ssrf.socket, 'getaddrinfo', fail)
    with pytest.raises(ValueError, match='dns resolution failed'):
        ssrf.validate_outbound_url('https://synthetic.invalid')


def test_ssrf_redirect_factory_refuses_302():
    from urllib.error import HTTPError
    from urllib.request import Request
    from email.message import Message
    from app.core.ssrf import RejectRedirects, safe_opener
    opener = safe_opener()
    handler = next(h for h in opener.handlers if isinstance(h, RejectRedirects))
    headers = Message()
    headers['Location'] = 'https://8.8.4.4/'
    request = Request('https://8.8.8.8/')
    assert handler.redirect_request(request, None, 302, 'Found', headers, headers['Location']) is None
    with pytest.raises(HTTPError) as exc:
        opener.error('http', request, io.BytesIO(b''), 302, 'Found', headers)
    assert exc.value.code == 302


def test_storage_legacy_paths_delete_states_and_root_changes(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.core.storage import storage
    first = tmp_path / 'first'
    first.mkdir()
    monkeypatch.setattr(settings, 'file_storage_root', str(first))
    legacy = first / 'legacy.txt'
    legacy.write_bytes(b'old')
    assert storage.resolve('legacy.txt') == legacy
    assert storage.resolve(str(legacy)) == legacy
    with pytest.raises(FileNotFoundError):
        storage.resolve('../outside.txt')
    assert storage.delete('../outside.txt') == 'failed'
    assert storage.delete('absent.txt') == 'missing'
    assert storage.delete('legacy.txt') == 'deleted'
    assert storage.delete('legacy.txt') == 'missing'
    target = first / 'blocked.txt'
    target.write_bytes(b'old')
    original = Path.unlink
    def refuse(path, *args, **kwargs):
        if path == target:
            raise OSError('synthetic unlink failure')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', refuse)
    assert storage.delete(str(target)) == 'failed'
    second = tmp_path / 'second'
    monkeypatch.setattr(settings, 'file_storage_root', str(second))
    assert storage.root == second
    key = storage.put_bytes(b'new', suffix='.TXT')
    assert (second / key).read_bytes() == b'new'
    with pytest.raises(FileNotFoundError):
        storage.resolve(str(target))


def test_storage_malicious_suffix_rejected(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.core.storage import storage
    monkeypatch.setattr(settings, 'file_storage_root', str(tmp_path))
    for suffix in ('/../x', '', '.toolongextension', None, '.a/b', '.a\\b'):
        with pytest.raises(ValueError):
            storage.put_bytes(b'synthetic', suffix=suffix)
    assert list(tmp_path.iterdir()) == []


def test_memory_pubsub_fixed_window_cleanup_and_lru():
    from app.core.redis_bus import MemoryBus
    bus = MemoryBus(capacity=2)
    received = []
    bus.subscribe('channel', lambda data: received.append(json.loads(data)))
    bus.subscribe('channel', lambda data: received.append(json.loads(data)))
    assert bus.publish('channel', {'text': '合成'}) == 2
    assert received == [{'text': '合成'}] * 2
    for moment in (100, 109):
        bus.window_hit(('ip', 'a'), window_seconds=10, now=moment)
    assert bus.window_blocked(('ip', 'a'), limit=2, window_seconds=10, now=109) == 1
    assert bus.window_blocked(('ip', 'a'), limit=2, window_seconds=10, now=110) == 0
    assert bus.tracked_keys() == 0
    for key in ('a', 'b', 'a', 'c'):
        bus.window_hit(('ip', key), window_seconds=10, now=200)
    assert list(bus._windows) == [('ip', 'a'), ('ip', 'c')]
    bus.cleanup(210, window_seconds=10)
    assert bus.tracked_keys() == 0
    bus.window_hit(('ip', 'a'), window_seconds=10, now=300)
    bus.reset()
    assert bus.tracked_keys() == 0


def test_redis_hash_protocol_fixed_boundary_ttl_cleanup_and_namespace():
    from app.core.redis_bus import MemoryBus, RedisBus
    fake = FakeRedis()
    first, second = RedisBus(fake, 'first'), RedisBus(fake, 'second')
    name = first._zkey(('::1', 'a:b'))
    assert first.window_blocked(('::1', 'a:b'), limit=2, window_seconds=60, now=100) == 0
    assert fake.calls == [('hgetall', name), ('delete', name)]
    fake.calls.clear()
    first.window_hit(('::1', 'a:b'), window_seconds=60, now=100)
    assert fake.calls == [('hgetall', name), ('hset', name, {'start': '100.0', 'count': '1'}),
                          ('pexpire', name, 60000)]
    fake.calls.clear()
    first.window_hit(('::1', 'a:b'), window_seconds=60, now=100)
    assert fake.calls == [('hgetall', name), ('hincrby', name, 'count', 1)]
    assert fake.hashes[name] == {'start': '100.0', 'count': '2'} and fake.ttls[name] == 60000
    fake.calls.clear()
    assert first.window_blocked(('::1', 'a:b'), limit=2, window_seconds=60, now=115) == 45
    assert fake.calls == [('hgetall', name)]
    assert first.window_blocked(('::1', 'a:b'), limit=2, window_seconds=60, now=160) == 0
    assert fake.calls[-2:] == [('hgetall', name), ('delete', name)]
    first.window_hit(('::1', 'a:b'), window_seconds=60, now=100)
    second.window_hit(('::1', 'a:b'), window_seconds=60, now=160)
    fake.calls.clear()
    first.cleanup(160, window_seconds=60)
    assert fake.calls == [('scan_iter', 'throttle:first:*'), ('hget', name, 'start'), ('delete', name)]
    assert first.tracked_keys() == 0 and second.tracked_keys() == 1
    first.window_hit(('::1', 'a:b'), window_seconds=60, now=170)
    fake.calls.clear()
    first.reset()
    assert fake.calls == [('scan_iter', 'throttle:first:*'), ('delete', name)]
    assert first.tracked_keys() == 0 and second.tracked_keys() == 1
    assert first._zkey(('::1', 'a:b')) != first._zkey(('::1:a', 'b'))

    for decoded in (False, True):
        boundary_fake = FakeRedis(decode_responses=decoded)
        memory, adapter = MemoryBus(), RedisBus(boundary_fake, 'boundary')
        observed = []
        for moment in (100, 109, 110):
            for bus in (memory, adapter):
                bus.window_hit(('ip', 'u'), window_seconds=10, now=moment)
            values = [bus.window_blocked(('ip', 'u'), limit=2, window_seconds=10, now=moment)
                      for bus in (memory, adapter)]
            assert values[0] == values[1]
            observed.append(values[0])
        assert observed == [0, 1, 0]
        assert [call[0] for call in boundary_fake.calls].count('pexpire') == 2
        assert boundary_fake.hashes[adapter._zkey(('ip', 'u'))] == {'start': '110.0', 'count': '1'}

        adapter.window_hit(('ip', 'u'), window_seconds=10, now=120)
        assert boundary_fake.calls[-3:] == [
            ('hgetall', adapter._zkey(('ip', 'u'))),
            ('hset', adapter._zkey(('ip', 'u')), {'start': '120.0', 'count': '1'}),
            ('pexpire', adapter._zkey(('ip', 'u')), 10000)]
        adapter.cleanup(129, window_seconds=10)
        assert adapter.tracked_keys() == 1
        adapter.cleanup(130, window_seconds=10)
        assert adapter.tracked_keys() == 0


def test_redis_pubsub_callback_isolation_and_close():
    from app.core.redis_bus import RedisBus
    assert FakePubSub().get_message(timeout=0) is None
    fake = FakeRedis()
    bus = RedisBus(fake, 'pubsub-test')
    assert bus.publish('channel', {'text': '合成'}) == 2
    assert fake.published == [('channel', json.dumps({'text': '合成'}, ensure_ascii=False))]
    received = []
    done = threading.Event()
    def callback(data):
        received.append(data)
        if len(received) == 1:
            raise ValueError('synthetic callback failure')
        done.set()
    bus.subscribe('channel', callback)
    subscription = fake.subscriptions[0]
    subscription.messages.put({'type': 'subscribe', 'data': 1})
    subscription.messages.put({'type': 'message', 'data': b'{"one":1}'})
    subscription.messages.put({'type': 'message', 'data': b'{"two":2}'})
    assert done.wait(2)
    bus.close()
    assert received == ['{"one":1}', '{"two":2}']
    assert subscription.closed and fake.closed
    assert all(not worker.is_alive() for _, worker in bus._subscriptions)


def test_redis_connection_errors_propagate_and_facade_degrades(monkeypatch):
    import redis
    from app.core.redis_bus import RedisBus, MemoryBus
    from app.core.config import settings
    from app.auth.routes import LoginThrottle, LoginPolicy
    class Broken(FakeRedis):
        def hgetall(self, *args):
            raise redis.RedisError('synthetic disconnect')
    broken = Broken()
    bus = RedisBus(broken, 'broken')
    with pytest.raises(redis.RedisError):
        bus.window_hit(('ip', 'u'), window_seconds=60, now=100)
    monkeypatch.setattr(settings, 'redis_url', 'redis://synthetic.invalid/0')
    monkeypatch.setattr(redis.Redis, 'from_url', lambda url: broken)
    throttle = LoginThrottle(LoginPolicy(limit=1, window_seconds=60))
    assert throttle.blocked_for('ip', 'u') == 0
    assert throttle.degraded and isinstance(throttle._bus, MemoryBus)
    throttle.register_failure('ip', 'u')
    assert throttle.blocked_for('ip', 'u') > 0
    second = LoginThrottle(LoginPolicy(limit=1, window_seconds=60))
    second.register_failure('other', 'u')
    assert second.degraded and second.blocked_for('other', 'u') > 0


def test_throttle_facades_are_independent_fixed_windows_and_datetime_cleanup(monkeypatch):
    from app.auth import routes
    from app.core.clock import FixedClock
    from app.core.config import settings
    monkeypatch.setattr(settings, 'redis_url', '')
    fixed = FixedClock(datetime(2026, 11, 22, tzinfo=timezone.utc))
    monkeypatch.setattr(routes, 'clock', fixed)
    success = routes.LoginThrottle(routes.LoginPolicy(limit=1, window_seconds=60))
    failure = routes.LoginThrottle(routes.LoginPolicy(limit=1, window_seconds=10))
    success.register_failure('::1', 'a:b')
    failure.register_failure('::1', 'a:b')
    assert success._bus is not failure._bus
    fixed.advance(seconds=10)
    assert failure.blocked_for('::1', 'a:b') == 0
    assert success.blocked_for('::1', 'a:b') == 50
    assert success.blocked_for('::1:a', 'b') == 0
    failure.reset()
    assert success.tracked_keys == 1
    failure.cleanup_locked(fixed.now())
    assert success.tracked_keys == 1
    success.cleanup_locked(fixed.now() + timedelta(seconds=50))
    assert success.tracked_keys == 0
    register = routes.RegisterThrottle()
    assert register.successes._bus is not register.failures._bus
    assert register.successes is not routes._LOGIN_THROTTLE


def test_get_bus_both_cached_branches_use_injected_fake(monkeypatch):
    import redis
    from app.core import redis_bus
    from app.core.config import settings
    monkeypatch.setattr(settings, 'redis_url', '')
    first = redis_bus.get_bus()
    assert isinstance(first, redis_bus.MemoryBus) and redis_bus.get_bus() is first
    redis_bus._bus_singleton = None
    monkeypatch.setattr(settings, 'redis_url', 'redis://synthetic.invalid/0')
    fake = FakeRedis()
    calls = []
    def factory(url, **kwargs):
        calls.append((url, kwargs))
        return fake
    monkeypatch.setattr(redis.Redis, 'from_url', factory)
    second = redis_bus.get_bus()
    assert isinstance(second, redis_bus.RedisBus) and second._client is fake
    assert redis_bus.get_bus() is second
    assert calls == [('redis://synthetic.invalid/0', {
        'socket_connect_timeout': 2, 'socket_timeout': 2, 'health_check_interval': 10,
    })]


def test_redis_facade_namespaces_and_reset_are_independent(monkeypatch):
    import redis
    from app.auth import routes
    from app.core.config import settings
    monkeypatch.setattr(settings, 'redis_url', 'redis://synthetic.invalid/0')
    fake = FakeRedis()
    monkeypatch.setattr(redis.Redis, 'from_url', lambda url: fake)
    first, second = routes.LoginThrottle(), routes.LoginThrottle()
    assert first._bus._ns != second._bus._ns
    first.register_failure('ip', 'u')
    second.register_failure('ip', 'u')
    first.reset()
    assert first.tracked_keys == 0 and second.tracked_keys == 1
