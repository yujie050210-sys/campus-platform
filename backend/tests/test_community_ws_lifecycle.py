"""M4-B3b lifecycle bounds with real isolated SQL and deterministic transports."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import logging
import threading
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from datetime import timedelta

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import Headers
from starlette.websockets import WebSocketDisconnect, WebSocketState

from app.auth.service import create_session
from app.community import service as chat, ws as module
from app.core import redis_bus
from app.core.db import engine
from app.db.models import ChatRestriction, ChatRoom, RoomEvent, School, User, UserSession


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch):
    monkeypatch.setattr(redis_bus, '_bus_singleton', redis_bus.MemoryBus())
    monkeypatch.setattr(module, 'hub', module.Hub())
    monkeypatch.setattr(module, '_runtimes', {})


def _identity(db, name='lifecycle-student', school_id=3442):
    if db.get(School, school_id) is None:
        db.add(School(id=school_id, code=str(school_id), name=f'Synthetic {school_id}', province='', city=''))
        db.flush()
    user = User(username=name, password_hash='synthetic', role='student', status='active', school_id=school_id)
    db.add(user)
    db.commit()
    raw, session = create_session(db, user)
    values = SimpleNamespace(user_id=user.id, session_id=session.id, token_hash=session.token_hash,
                             raw=raw, csrf=session.csrf_token, school_id=school_id)
    db.rollback()
    return values


def _room(db, school_id=3442):
    room_id = chat.default_room(db, school_id).id
    db.commit()
    db.rollback()
    return room_id


@contextmanager
def _observe_sessions(monkeypatch):
    state = SimpleNamespace(created=[], closed=[], active=set(), sql=[])

    class ObservedSession(Session):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.marker = id(self)
            state.created.append((self.marker, threading.get_ident()))
            state.active.add(self.marker)

        def close(self):
            try:
                super().close()
            finally:
                if self.marker in state.active:
                    state.closed.append(self.marker)
                    state.active.remove(self.marker)

    def record_sql(connection, cursor, statement, parameters, context, executemany):
        state.sql.append((threading.get_ident(), statement, parameters))

    monkeypatch.setattr(module, 'SessionLocal', sessionmaker(bind=engine, class_=ObservedSession, expire_on_commit=False))
    event.listen(engine, 'before_cursor_execute', record_sql)
    try:
        yield state
    finally:
        event.remove(engine, 'before_cursor_execute', record_sql)


class _HandshakeObserved(BaseException):
    pass


class _Socket:
    def __init__(self, identity=None, room_id=1, *, stop_at_accept=False, observer=None):
        self.application_state = WebSocketState.CONNECTING
        self.headers = Headers({'host': 'testserver', 'x-csrf-token': identity.csrf} if identity else {'host': 'testserver'})
        self.cookies = {module.settings.session_cookie: identity.raw} if identity else {}
        self.query_params = {'room_id': str(room_id), 'last_event_seq': '0'}
        self.url = SimpleNamespace(scheme='ws')
        self.stop_at_accept = stop_at_accept
        self.observer = observer
        self.frames, self.closes, self.network = [], [], []

    def boundary(self, kind):
        self.network.append((kind, engine.pool.checkedout(), len(self.observer.active) if self.observer else 0))

    async def accept(self):
        self.boundary('accept')
        self.application_state = WebSocketState.CONNECTED
        if self.stop_at_accept:
            raise _HandshakeObserved()

    async def send_text(self, data):
        self.boundary('send')
        self.frames.append(json.loads(data))

    async def close(self, code):
        self.boundary('close')
        self.closes.append(code)
        self.application_state = WebSocketState.DISCONNECTED

    async def receive_text(self):
        raise WebSocketDisconnect(1000)


def _connection(identity, room_id, socket=None):
    socket = socket or _Socket()
    socket.application_state = WebSocketState.CONNECTED
    connection = module.Connection(socket, identity.user_id, identity.session_id, identity.token_hash, room_id)
    connection.school_id = identity.school_id
    connection.room_kind = 'campus'
    connection.syncing = False
    return connection


def test_handshake_auth_csrf_and_room_share_one_closed_worker_session(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    with _observe_sessions(monkeypatch) as observed:
        async def scenario():
            loop_thread = threading.get_ident()
            socket = _Socket(identity, room_id, stop_at_accept=True, observer=observed)
            with pytest.raises(_HandshakeObserved):
                await module.websocket_endpoint(socket)
            assert len(observed.created) == len(observed.closed) == 1
            assert observed.sql and all(thread != loop_thread for thread, _, _ in observed.sql)
            assert all(thread != loop_thread for _, thread in observed.created)
            assert socket.network == [('accept', 0, 0)]
        asyncio.run(scenario())


def test_require_reads_current_session_and_room_in_one_short_transaction(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    with _observe_sessions(monkeypatch) as observed:
        async def scenario():
            actor = await module._require(_connection(identity, room_id))
            assert actor.user_id == identity.user_id
            assert len(observed.created) == len(observed.closed) == 1
            assert not observed.active and engine.pool.checkedout() == 0
        asyncio.run(scenario())


def test_non_event_guard_validates_once_before_network(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    original_require = module._require
    calls = []

    async def require(connection):
        calls.append(connection)
        return await original_require(connection)

    monkeypatch.setattr(module, '_require', require)
    with _observe_sessions(monkeypatch) as observed:
        async def scenario():
            socket = _Socket(observer=observed)
            connection = _connection(identity, room_id, socket)
            assert await module._guarded_send(connection, {'type': 'ping'}) is not None
            assert len(calls) == 1
            assert socket.frames == [{'type': 'ping'}]
            assert all(checkedout == active == 0 for _, checkedout, active in socket.network)
        asyncio.run(scenario())


def test_presence_throttle_precedes_any_database_validation(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    with _observe_sessions(monkeypatch) as observed:
        async def scenario():
            connection = _connection(identity, room_id)
            module.hub.register(connection)
            module.hub.presence_at[room_id] = module.time.monotonic()
            try:
                await module.broadcast_presence(room_id)
                assert observed.created == [] and observed.sql == []
                assert connection.websocket.frames == []
            finally:
                module.hub.unregister(connection)
        asyncio.run(scenario())


def _event(db, room_id):
    db.add(RoomEvent(room_id=room_id, seq=1, event_type='synthetic'))
    db.get(ChatRoom, room_id).last_seq = 1
    db.commit()
    db.rollback()


def test_event_guard_revalidates_after_async_projection_and_blocks_revoked_session(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    _event(db_session, room_id)
    original_require, original_event = module._require, module._event_for_viewer
    calls, projection_threads = [], []
    loaded, release = threading.Event(), threading.Event()

    async def require(connection):
        calls.append(connection)
        return await original_require(connection)

    def project(*args):
        result = original_event(*args)
        projection_threads.append(threading.get_ident())
        loaded.set()
        if not release.wait(2):
            raise AssertionError('projection release was not signaled')
        return result

    monkeypatch.setattr(module, '_require', require)
    monkeypatch.setattr(module, '_event_for_viewer', project)

    async def scenario():
        socket = _Socket()
        connection = _connection(identity, room_id, socket)
        sending = asyncio.create_task(module._guarded_send(connection, {'type': 'event', 'seq': 1}))
        try:
            assert await asyncio.wait_for(asyncio.to_thread(loaded.wait, 2), 2)
            with Session(engine) as other:
                other.get(UserSession, identity.session_id).revoked_at = chat.clock.now().replace(tzinfo=None)
                other.commit()
            release.set()
            assert await asyncio.wait_for(sending, 2) is None
            assert len(calls) == 2
            assert projection_threads and projection_threads[0] != threading.get_ident()
            assert socket.closes == [4001]
            assert socket.frames and all(frame['type'] == 'error' for frame in socket.frames)
        finally:
            release.set()
            sending.cancel()
            await asyncio.gather(sending, return_exceptions=True)
    asyncio.run(scenario())


def test_sync_sends_already_projected_events_without_reloading_each_event(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    _event(db_session, room_id)
    projections = []
    original = module._event_for_viewer

    def record(*args):
        projections.append(args)
        return original(*args)

    monkeypatch.setattr(module, '_event_for_viewer', record)

    async def scenario():
        socket = _Socket(identity, room_id)
        await module.websocket_endpoint(socket)
        events = [frame for frame in socket.frames if frame['type'] == 'event']
        assert [frame['seq'] for frame in events] == [1]
        assert events[0]['event']['type'] == 'synthetic'
        assert projections == []
        assert any(frame['type'] == 'sync.end' for frame in socket.frames)
    asyncio.run(scenario())


def _session_queries(observed):
    return [(sql.lower(), parameters) for _, sql, parameters in observed.sql
            if sql.lstrip().lower().startswith('select') and 'user_session' in sql.lower()]


def test_presence_batches_token_hashes_once_and_targets_only_invalid_peers(db_session, monkeypatch):
    identities = [_identity(db_session, f'presence-peer-{index}') for index in range(8)]
    room_id = _room(db_session)
    db_session.get(UserSession, identities[2].session_id).revoked_at = chat.clock.now().replace(tzinfo=None)
    db_session.get(UserSession, identities[3].session_id).expires_at = chat.clock.now().replace(tzinfo=None) - timedelta(seconds=1)
    db_session.get(User, identities[4].user_id).status = 'disabled'
    db_session.get(User, identities[5].user_id).role = 'admin'
    db_session.add(School(id=98761, code='98761', name='Other synthetic school', province='', city=''))
    db_session.flush()
    db_session.get(User, identities[6].user_id).school_id = 98761
    db_session.commit()
    db_session.rollback()
    with _observe_sessions(monkeypatch) as observed:
        async def scenario():
            peers = [_connection(identity, room_id, _Socket(observer=observed)) for identity in identities]
            peers[7].token_hash = 'missing-synthetic-session'
            for peer in peers:
                module.hub.register(peer)
            try:
                await module.broadcast_presence(room_id, force=True)
                assert len(observed.created) == len(observed.closed) == 1
                queries = _session_queries(observed)
                assert len(queries) == 1 and 'token_hash in (' in queries[0][0]
                assert len(queries[0][1]) >= len(peers)
                room_queries = [sql.lower() for _, sql, _ in observed.sql
                                if sql.lstrip().lower().startswith('select') and 'chat_room' in sql.lower()
                                and 'user_session' not in sql.lower()]
                assert len(room_queries) == 1 and ' in (' in room_queries[0]
                for index in (0, 1):
                    assert [frame['type'] for frame in peers[index].websocket.frames] == ['presence']
                    assert peers[index].websocket.closes == []
                for index, code in ((2, 4001), (3, 4001), (4, 4001), (5, 4003), (6, 4004), (7, 4001)):
                    assert peers[index].websocket.closes == [code]
                    assert peers[index].websocket.frames and all(frame['type'] == 'error' for frame in peers[index].websocket.frames)
                assert all(checkedout == active == 0 for peer in peers for _, checkedout, active in peer.websocket.network)
            finally:
                for peer in peers:
                    module.hub.unregister(peer)
        asyncio.run(scenario())


def test_business_broadcast_does_not_trigger_presence_database_work(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    presence_calls, catchups = [], []

    async def presence(*args, **kwargs):
        presence_calls.append(args)

    async def catch_up(connection, through_seq=None):
        catchups.append(connection)

    monkeypatch.setattr(module, 'broadcast_presence', presence)
    monkeypatch.setattr(module, '_catch_up', catch_up)

    async def scenario():
        connection = _connection(identity, room_id)
        module.hub.register(connection)
        try:
            await module.broadcast(room_id, {'type': 'event', 'seq': 1})
            assert catchups == [connection]
            assert presence_calls == []
        finally:
            module.hub.unregister(connection)
    asyncio.run(scenario())


@pytest.mark.parametrize('guard', ['wrong_csrf', 'admin', 'other_school', 'closed_room', 'restricted'])
def test_optimized_handshake_preserves_student_school_csrf_room_and_restriction_guards(db_session, monkeypatch, guard):
    identity = _identity(db_session)
    room_id = _room(db_session)
    code = 4003
    if guard == 'admin':
        db_session.get(User, identity.user_id).role = 'admin'
    elif guard == 'other_school':
        db_session.add(School(id=98762, code='98762', name='Other synthetic school', province='', city=''))
        db_session.flush()
        db_session.get(User, identity.user_id).school_id = 98762
        code = 4004
    elif guard == 'closed_room':
        db_session.get(ChatRoom, room_id).is_open = False
        code = 4004
    elif guard == 'restricted':
        db_session.add(ChatRestriction(user_id=identity.user_id, created_by=identity.user_id, reason='synthetic'))
    db_session.commit()
    db_session.rollback()
    with _observe_sessions(monkeypatch) as observed:
        async def scenario():
            socket = _Socket(identity, room_id, observer=observed)
            if guard == 'wrong_csrf':
                socket.headers = Headers({'host': 'testserver', 'x-csrf-token': 'wrong-synthetic'})
            await module.websocket_endpoint(socket)
            assert socket.closes == [code]
            assert all(frame['type'] == 'error' for frame in socket.frames)
            if guard == 'restricted':
                assert socket.frames[0]['code'] == 'RESTRICTED'
            else:
                assert socket.frames == []
            assert all(checkedout == active == 0 for _, checkedout, active in socket.network)
            assert len(observed.created) == len(observed.closed) == 1
        asyncio.run(scenario())


def test_join_unicasts_presence_without_resetting_existing_room_throttle(db_session):
    identity = _identity(db_session)
    room_id = _room(db_session)

    async def scenario():
        existing = _connection(identity, room_id)
        module.hub.register(existing)
        stamp = module.time.monotonic()
        module.hub.presence_at[room_id] = stamp
        socket = _Socket(identity, room_id)
        try:
            await module.websocket_endpoint(socket)
            assert len([frame for frame in socket.frames if frame['type'] == 'presence']) == 1
            assert existing.websocket.frames == []
            assert module.hub.presence_at[room_id] == stamp
        finally:
            module.hub.unregister(existing)
    asyncio.run(scenario())


def test_leave_respects_existing_presence_throttle_before_database_reads(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    with _observe_sessions(monkeypatch) as observed:
        async def scenario():
            leaving, staying = _connection(identity, room_id), _connection(identity, room_id)
            module.hub.register(leaving)
            module.hub.register(staying)
            stamp = module.time.monotonic()
            module.hub.presence_at[room_id] = stamp
            try:
                await module._closing(leaving, 1000, room_id)
                assert observed.created == [] and observed.sql == []
                assert staying.websocket.frames == []
                assert module.hub.presence_at[room_id] == stamp
            finally:
                module.hub.unregister(leaving)
                module.hub.unregister(staying)
        asyncio.run(scenario())


def test_same_worker_duplicate_event_hint_loads_catchup_page_once(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    _event(db_session, room_id)
    original = module._sync_page
    reads = []

    def page(*args, **kwargs):
        reads.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, '_sync_page', page)

    async def scenario():
        connection = _connection(identity, room_id)
        # Local broadcast and the queued local runtime hint can race for the
        # same durable sequence; lock ownership must make the second a no-op.
        await asyncio.gather(module._catch_up(connection, 1), module._catch_up(connection, 1))
        assert len(reads) == 1
        assert connection.last_sent_seq == 1
        assert [frame['seq'] for frame in connection.websocket.frames if frame['type'] == 'event'] == [1]
    asyncio.run(scenario())


def test_reconcile_batches_live_tokens_and_refuses_revoked_peer_before_catchup(db_session, monkeypatch):
    identities = [_identity(db_session, f'reconcile-peer-{index}') for index in range(3)]
    room_id = _room(db_session)
    db_session.get(UserSession, identities[2].session_id).revoked_at = chat.clock.now().replace(tzinfo=None)
    db_session.commit()
    db_session.rollback()
    monkeypatch.setattr(module.settings, 'ws_reconcile_interval_seconds', 1)
    monkeypatch.setattr(module, 'bus_ready', lambda: True)
    original_sleep = asyncio.sleep
    ticks, caught_up = [], []

    class StopCycle(BaseException):
        pass

    async def one_cycle(seconds):
        ticks.append(seconds)
        if len(ticks) > 1:
            raise StopCycle()
        await original_sleep(0)

    async def catch_up(connection, *args, **kwargs):
        caught_up.append(connection)

    monkeypatch.setattr(module.asyncio, 'sleep', one_cycle)
    monkeypatch.setattr(module, '_catch_up', catch_up)
    with _observe_sessions(monkeypatch) as observed:
        async def scenario():
            peers = [_connection(identity, room_id, _Socket(observer=observed)) for identity in identities]
            for peer in peers:
                module.hub.register(peer)
            runtime = module.CommunityRuntime(asyncio.get_running_loop())
            runtime.rooms.add(room_id)
            try:
                with pytest.raises(StopCycle):
                    await runtime.reconcile()
                assert len(observed.created) == len(observed.closed) == 1
                queries = _session_queries(observed)
                assert len(queries) == 1 and 'token_hash in (' in queries[0][0]
                room_queries = [sql.lower() for _, sql, _ in observed.sql
                                if sql.lstrip().lower().startswith('select') and 'chat_room' in sql.lower()
                                and 'user_session' not in sql.lower()]
                assert len(room_queries) == 1 and ' in (' in room_queries[0]
                assert set(caught_up) == set(peers[:2])
                assert peers[2].websocket.closes == [4001]
                assert all(frame['type'] == 'error' for frame in peers[2].websocket.frames)
                assert all(checkedout == active == 0 for _, checkedout, active in peers[2].websocket.network)
            finally:
                for peer in peers:
                    module.hub.unregister(peer)
        asyncio.run(scenario())


def test_sender_waiting_for_send_lock_rechecks_revocation_before_network(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)

    async def scenario():
        class ObservedLock:
            def __init__(self):
                self.lock = asyncio.Lock()
                self.waiter_entered = asyncio.Event()

            async def acquire(self):
                if self.lock.locked():
                    self.waiter_entered.set()
                return await self.lock.acquire()

            def release(self):
                self.lock.release()

            def locked(self):
                return self.lock.locked()

            async def __aenter__(self):
                await self.acquire()
                return self

            async def __aexit__(self, *args):
                self.release()

        connection = _connection(identity, room_id)
        connection.send_lock = ObservedLock()
        await connection.send_lock.acquire()
        sending = asyncio.create_task(module._guarded_send(connection, {'type': 'ping'}))
        try:
            await asyncio.wait_for(connection.send_lock.waiter_entered.wait(), 2)
            with Session(engine) as other:
                other.get(UserSession, identity.session_id).revoked_at = chat.clock.now().replace(tzinfo=None)
                other.commit()
            connection.send_lock.release()
            assert await asyncio.wait_for(sending, 2) is None
            assert connection.websocket.closes == [4001]
            assert connection.websocket.frames and all(frame['type'] == 'error' for frame in connection.websocket.frames)
            assert connection.websocket.frames[0]['code'] == 'UNAUTHORIZED'
        finally:
            if connection.send_lock.locked():
                connection.send_lock.release()
            sending.cancel()
            await asyncio.gather(sending, return_exceptions=True)
    asyncio.run(scenario())


def test_normal_transport_disconnect_unregisters_without_error_log(db_session, caplog):
    identity = _identity(db_session)
    room_id = _room(db_session)

    class DisconnectedSocket(_Socket):
        async def send_text(self, data):
            raise WebSocketDisconnect(1000)

    async def scenario():
        connection = _connection(identity, room_id, DisconnectedSocket())
        module.hub.register(connection)
        assert await module._guarded_send(connection, {'type': 'ping'}) is None
        assert connection.closed and connection not in module.hub.snapshot(room_id)

    with caplog.at_level(logging.ERROR, logger=module.__name__):
        asyncio.run(scenario())
    assert [record for record in caplog.records if record.name == module.__name__ and record.levelno >= logging.ERROR] == []


@pytest.mark.parametrize('boundary', ['send', 'handshake'])
def test_unexpected_exception_log_records_type_without_secret_payload(db_session, monkeypatch, caplog, boundary):
    identity = _identity(db_session)
    room_id = _room(db_session)

    class FailingSocket(_Socket):
        async def send_text(self, data):
            raise RuntimeError('synthetic-secret-marker')

    def failing_handshake(*args, **kwargs):
        raise RuntimeError('synthetic-secret-marker')

    async def scenario():
        if boundary == 'handshake':
            monkeypatch.setattr(module, '_handshake', failing_handshake)
            with pytest.raises(RuntimeError, match='synthetic-secret-marker'):
                await module.websocket_endpoint(_Socket(identity, room_id))
        else:
            connection = _connection(identity, room_id, FailingSocket())
            module.hub.register(connection)
            assert await module._guarded_send(connection, {'type': 'ping'}) is None
            assert connection.closed

    with caplog.at_level(logging.ERROR, logger=module.__name__):
        asyncio.run(scenario())
    records = [record for record in caplog.records if record.name == module.__name__ and record.levelno >= logging.ERROR]
    assert records and all('RuntimeError' in record.getMessage() for record in records)
    assert 'synthetic-secret-marker' not in caplog.text
    assert all(record.exc_info is None for record in records)


def test_batched_presence_proof_expiring_while_send_lock_waits_refuses_without_requery(db_session, monkeypatch):
    from app.core.clock import FixedClock

    identity = _identity(db_session)
    room_id = _room(db_session)
    frozen = FixedClock(chat.clock.now())
    expires_at = (frozen.now() + timedelta(seconds=1)).replace(tzinfo=None)
    db_session.get(UserSession, identity.session_id).expires_at = expires_at
    db_session.commit()
    db_session.rollback()
    monkeypatch.setattr(chat, 'clock', frozen)
    with _observe_sessions(monkeypatch) as observed:
        async def scenario():
            class ObservedLock:
                def __init__(self):
                    self.lock = asyncio.Lock()
                    self.waiter_entered = asyncio.Event()

                async def acquire(self):
                    if self.lock.locked():
                        self.waiter_entered.set()
                    return await self.lock.acquire()

                def release(self):
                    self.lock.release()

                def locked(self):
                    return self.lock.locked()

                async def __aenter__(self):
                    await self.acquire()
                    return self

                async def __aexit__(self, *args):
                    self.release()

            socket = _Socket(observer=observed)
            connection = _connection(identity, room_id, socket)
            connection.send_lock = ObservedLock()
            module.hub.register(connection)
            await connection.send_lock.acquire()
            sending = asyncio.create_task(module.broadcast_presence(room_id, force=True))
            try:
                await asyncio.wait_for(connection.send_lock.waiter_entered.wait(), 2)
                assert len(observed.created) == len(observed.closed) == 1
                frozen.advance(seconds=1)
                assert frozen.now().replace(tzinfo=None) == expires_at
                connection.send_lock.release()
                await asyncio.wait_for(sending, 2)
                assert socket.closes == [4001]
                assert socket.frames and all(frame['type'] == 'error' for frame in socket.frames)
                assert len(observed.created) == len(observed.closed) == 1
                selects = [sql.lower() for _, sql, _ in observed.sql if sql.lstrip().lower().startswith('select')]
                assert len(selects) == 2
                assert len(_session_queries(observed)) == 1 and 'token_hash in (' in _session_queries(observed)[0][0]
                assert any('chat_room' in sql and ' in (' in sql for sql in selects)
                assert all(checkedout == active == 0 for _, checkedout, active in socket.network)
            finally:
                if connection.send_lock.locked():
                    connection.send_lock.release()
                sending.cancel()
                await asyncio.gather(sending, return_exceptions=True)
                module.hub.unregister(connection)
        asyncio.run(scenario())


def _events(db, room_id, count):
    db.execute(RoomEvent.__table__.insert(), [
        {'room_id': room_id, 'seq': seq, 'event_type': 'synthetic'}
        for seq in range(1, count + 1)
    ])
    db.get(ChatRoom, room_id).last_seq = count
    db.commit()
    db.rollback()


def test_three_event_initial_sync_uses_two_sessions_through_join_presence(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    _events(db_session, room_id, 3)
    original_guard = module._guarded_send
    calls = []

    async def observed_guard(connection, payload, **kwargs):
        calls.append((payload['type'], kwargs.get('validated')))
        return await original_guard(connection, payload, **kwargs)

    monkeypatch.setattr(module, '_guarded_send', observed_guard)
    with _observe_sessions(monkeypatch) as observed:
        async def scenario():
            class CountAtReceive(_Socket):
                async def receive_text(self):
                    # The entire initial sync and the unicast join frame have
                    # finished. Teardown cannot inflate this admission budget.
                    assert len(observed.created) == len(observed.closed) == 2
                    raise WebSocketDisconnect(1000)

            socket = CountAtReceive(identity, room_id, observer=observed)
            await module.websocket_endpoint(socket)
            assert [frame['type'] for frame in socket.frames] == [
                'sync.begin', 'event', 'event', 'event', 'sync.end', 'presence',
            ]
            assert [frame['seq'] for frame in socket.frames if frame['type'] == 'event'] == [1, 2, 3]
            assert socket.frames[0]['high_water'] == 3
            assert socket.frames[-2] == {'type': 'sync.end', 'through_seq': 3, 'has_more': False}
            assert all(proof is not None for kind, proof in calls if kind in {'sync.begin', 'sync.end', 'presence'})
            assert all(checkedout == active == 0 for _, checkedout, active in socket.network)
        asyncio.run(scenario())


def test_sync_high_water_is_handshake_snapshot_without_second_room_query(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    _events(db_session, room_id, 3)
    late_queries = []
    original_high_water = getattr(module, '_room_high_water', None)

    def high_water(*args):
        late_queries.append(args)
        return original_high_water(*args) if original_high_water is not None else 3

    monkeypatch.setattr(module, '_room_high_water', high_water, raising=False)

    async def scenario():
        class AppendAtAccept(_Socket):
            async def accept(self):
                await super().accept()
                # A committed event after the handshake must not move that
                # handshake's sync high-water snapshot.
                with Session(engine) as other:
                    other.add(RoomEvent(room_id=room_id, seq=4, event_type='after-handshake'))
                    other.get(ChatRoom, room_id).last_seq = 4
                    other.commit()

        socket = AppendAtAccept(identity, room_id)
        await module.websocket_endpoint(socket)
        assert socket.frames[0]['high_water'] == 3
        assert [frame['seq'] for frame in socket.frames if frame['type'] == 'event'] == [1, 2, 3]
        assert late_queries == []
    asyncio.run(scenario())


def test_large_initial_sync_revalidates_each_page_without_per_event_sessions(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    _events(db_session, room_id, 10001)
    original_validate, original_page = module.validate_session_now, module._sync_page
    page_checks, current_checks = [], []

    def validate(db, token):
        current_checks.append((threading.get_ident(), token))
        return original_validate(db, token)

    def page(*args, **kwargs):
        before = len(current_checks)
        result = original_page(*args, **kwargs)
        page_checks.append(len(current_checks) - before)
        return result

    monkeypatch.setattr(module, 'validate_session_now', validate)
    monkeypatch.setattr(module, '_sync_page', page)
    with _observe_sessions(monkeypatch) as observed:
        async def scenario():
            class CountAtReceive(_Socket):
                async def receive_text(self):
                    assert len(observed.created) == len(observed.closed) == 21
                    raise WebSocketDisconnect(1000)

            socket = CountAtReceive(identity, room_id, observer=observed)
            await module.websocket_endpoint(socket)
            events = [frame['seq'] for frame in socket.frames if frame['type'] == 'event']
            assert events == list(range(1, 10001))
            assert page_checks == [1] * 20
            assert len(current_checks) == 21
            assert next(frame for frame in socket.frames if frame['type'] == 'sync.end') == {
                'type': 'sync.end', 'through_seq': 10000, 'has_more': True,
            }
        asyncio.run(scenario())


def test_page_boundary_revocation_stops_further_initial_sync_data(db_session, monkeypatch):
    identity = _identity(db_session)
    room_id = _room(db_session)
    _events(db_session, room_id, 10001)
    original_page = module._sync_page
    pages = []

    def page(*args, **kwargs):
        pages.append(args[2])
        return original_page(*args, **kwargs)

    monkeypatch.setattr(module, '_sync_page', page)

    async def scenario():
        class RevokeAtFirstPageEnd(_Socket):
            async def send_text(self, data):
                await super().send_text(data)
                frame = self.frames[-1]
                if frame.get('type') == 'event' and frame.get('seq') == 500:
                    with Session(engine) as other:
                        other.get(UserSession, identity.session_id).revoked_at = chat.clock.now().replace(tzinfo=None)
                        other.commit()

        socket = RevokeAtFirstPageEnd(identity, room_id)
        await module.websocket_endpoint(socket)
        assert pages == [0, 500]
        assert socket.closes == [4001]
        assert [frame['seq'] for frame in socket.frames if frame['type'] == 'event'] == list(range(1, 501))
        assert all(frame['type'] not in {'sync.end', 'presence'} for frame in socket.frames)
        assert socket.frames[-1]['type'] == 'error'
    asyncio.run(scenario())


def test_ensure_complete_room_set_does_not_commit_callers_transaction(db_session, monkeypatch):
    identity = _identity(db_session)
    rooms = chat.ensure_community_rooms(db_session, identity.school_id)
    expected = {(room.room_kind, room.school_id) for room in rooms}
    db_session.rollback()
    commits = []
    original_commit = db_session.commit

    def commit():
        commits.append(True)
        return original_commit()

    monkeypatch.setattr(db_session, 'commit', commit)
    user = db_session.get(User, identity.user_id)
    user.display_name = 'caller-owned-uncommitted-value'
    actual = chat.ensure_community_rooms(db_session, identity.school_id)
    assert {(room.room_kind, room.school_id) for room in actual} == expected
    assert commits == []
    db_session.rollback()
    assert db_session.get(User, identity.user_id).display_name != 'caller-owned-uncommitted-value'


@pytest.mark.parametrize('field,value', [('room_kind', 'caller-pending-kind'), ('school_id', None)])
def test_complete_room_lookup_uses_persisted_scope_without_flushing_dirty_room(db_session, monkeypatch, field, value):
    identity = _identity(db_session)
    rooms = chat.ensure_community_rooms(db_session, identity.school_id)
    original_ids = [room.id for room in rooms]
    room = rooms[0]
    original_value = getattr(room, field)
    setattr(room, field, value)

    def unexpected_write(*args, **kwargs):
        pytest.fail('A complete persisted room set must not flush or commit the caller transaction')

    with monkeypatch.context() as guarded:
        guarded.setattr(db_session, 'flush', unexpected_write)
        guarded.setattr(db_session, 'commit', unexpected_write)
        actual = chat.ensure_community_rooms(db_session, identity.school_id)
        assert [item.id for item in actual] == original_ids
        assert actual[0] is room
        assert getattr(room, field) == value
    db_session.rollback()
    assert getattr(room, field) == original_value


def test_sync_proof_expiry_uses_current_auth_clock(db_session, monkeypatch):
    from datetime import datetime, timezone
    from app.auth import service as auth_service
    from app.core.clock import FixedClock

    # The auth clock owns UserSession creation and validate_session_now. A
    # different business clock must not invalidate a freshly checked sync page.
    monkeypatch.setattr(auth_service, 'clock', FixedClock(datetime(2020, 1, 1, tzinfo=timezone.utc)))
    identity = _identity(db_session)
    room_id = _room(db_session)
    _events(db_session, room_id, 3)

    async def scenario():
        socket = _Socket(identity, room_id)
        await module.websocket_endpoint(socket)
        assert [frame['type'] for frame in socket.frames] == [
            'sync.begin', 'event', 'event', 'event', 'sync.end', 'presence',
        ]
        assert socket.closes == [1000]
    asyncio.run(scenario())


def _stress_module(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'deploy' / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('lifecycle_stress_fixture', scripts / 'stress_ws.py')
    stress = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stress)
    return stress


def test_stress_ramp_staggers_starts_before_full_steady_window_and_passes_room(db_session, monkeypatch, tmp_path):
    stress = _stress_module(monkeypatch)
    clock, starts, discovery = [100.0], [], []
    monkeypatch.setattr(stress, 'time', SimpleNamespace(monotonic=lambda: clock[0], perf_counter=lambda: clock[0],
        sleep=lambda seconds: clock.__setitem__(0, clock[0] + max(0, seconds))))
    monkeypatch.setenv('LIFECYCLE_STRESS_TOKENS', json.dumps(['synthetic-0', 'synthetic-1', 'synthetic-2', 'synthetic-3']))
    monkeypatch.setattr(stress, 'local_url', lambda *args, **kwargs: None)
    monkeypatch.setattr(stress, 'http_base', lambda url: 'http://127.0.0.1:8000')
    monkeypatch.setattr(stress, 'require_synthetic', lambda *args: 4)
    monkeypatch.setattr(stress, 'http_request', lambda *args, **kwargs: (200, {'status': 'ok'}, 1))
    monkeypatch.setattr(stress, 'compensate', lambda *args, **kwargs: {
        'cursor': 0, 'events': 0, 'pages': 1, 'has_more_observed': False,
    })

    def discover(*args, **kwargs):
        discovery.append(args)
        return 'ws://127.0.0.1:8000/ws?room_id=17&last_event_seq=0', 17

    def worker(index, token, args, stop, evidence, room_id=None):
        starts.append((index, clock[0], room_id))
        evidence.connection(index, True, SimpleNamespace(sock=SimpleNamespace(shutdown=lambda how: None)))
        evidence.record('ws', 'connect_sync', index, 'ok')

    class ImmediateThread:
        def __init__(self, target, args=(), kwargs=None, daemon=None):
            self.target, self.args, self.kwargs = target, args, kwargs or {}

        def start(self):
            self.target(*self.args, **self.kwargs)

        def join(self, timeout=None):
            pass

        def is_alive(self):
            return False

    monkeypatch.setattr(stress, 'room_url', discover)
    monkeypatch.setattr(stress, 'websocket_worker', worker)
    monkeypatch.setattr(stress, 'threading', SimpleNamespace(Thread=ImmediateThread, Event=threading.Event, Lock=threading.Lock))
    output = tmp_path / 'stress-ramp'
    result = stress.main(['--out-dir', str(output), '--execute', '--synthetic-confirm',
        '--tokens-env', 'LIFECYCLE_STRESS_TOKENS', '--ws-clients', '4', '--rag-clients', '0',
        '--metrics-clients', '0', '--pdf-bytes', '0', '--idle-seconds', '0', '--ws-ramp-seconds', '2',
        '--ws-seconds', '3', '--mixed-seconds', '0', '--cooldown-seconds', '0'])
    summary = json.loads((output / 'summary.json').read_text(encoding='utf-8'))
    assert result == 3 and len(starts) == 4
    assert [room_id for _, _, room_id in starts] == [17] * 4
    assert len(discovery) == 1
    assert all(left[1] < right[1] for left, right in zip(starts, starts[1:]))
    assert starts[-1][1] < starts[0][1] + 2
    assert summary['ws_room_id'] == 17
    assert summary['phase_timing']['ws_ramp']['requested_seconds'] == 2
    assert summary['phase_timing']['ws_ramp']['elapsed_seconds'] >= 2
    assert summary['phase_timing']['ws']['requested_seconds'] == 3
    assert summary['phase_timing']['ws']['elapsed_seconds'] >= 3
    assert clock[0] >= starts[0][1] + 5
    assert summary['ws_ramp']['clients_started'] == 4
    assert summary['ws_ramp']['active_at_steady_start'] == 4


def test_stress_worker_uses_preselected_room_without_per_connection_discovery(monkeypatch, tmp_path):
    stress = _stress_module(monkeypatch)
    stop = threading.Event()
    seen = []

    def discover(url, token, timeout, *, cursor=None):
        from urllib.parse import parse_qs, urlsplit
        query = parse_qs(urlsplit(url).query)
        assert query.get('room_id') == ['17'], 'A worker must receive the resolved room instead of rediscovering it'
        seen.append(url)
        return url, 17

    class Socket:
        def __init__(self, url, token, timeout):
            pass

        def close(self):
            pass

    def sync(*args, **kwargs):
        stop.set()
        return {'cursor': 0, 'ws_events': 0, 'rest_events': 0, 'rest_pages': 0,
                'degraded': True, 'has_more_observed': False}

    monkeypatch.setattr(stress, 'room_url', discover)
    monkeypatch.setattr(stress, 'WebSocket', Socket)
    monkeypatch.setattr(stress, 'synchronize', sync)
    monkeypatch.setattr(stress, 'http_base', lambda url: 'http://127.0.0.1:8000')
    args = SimpleNamespace(url='ws://127.0.0.1:8000/ws', timeout=1, message_interval=0,
                           heartbeat_seconds=20, max_reconnects=0)
    evidence = stress.Evidence(tmp_path / 'worker-room')
    try:
        stress.websocket_worker(0, 'synthetic-token', args, stop, evidence, room_id=17)
        assert len(seen) == 1
        assert any(row[2] == 'connect_sync' and row[4] == 'ok' for row in evidence.rows)
    finally:
        evidence.close()


def test_stress_plan_exposes_default_ten_second_ramp_without_execution(monkeypatch, tmp_path):
    stress = _stress_module(monkeypatch)
    output = tmp_path / 'plan-only'
    assert stress.main(['--out-dir', str(output)]) == 2
    plan = json.loads((output / 'plan.json').read_text(encoding='utf-8'))
    assert plan['executed'] is False
    assert plan['ws_ramp_seconds'] == plan['phases_seconds']['ws_ramp'] == 10
