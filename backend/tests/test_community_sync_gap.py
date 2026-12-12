"""Durable event paging and authority after governance events."""
import pytest
from sqlalchemy import select
from app.community import service as chat
from app.db.models import ChatRoom, ChatMessage, RoomEvent
from backend.tests.test_community_feed_and_presence import actor,isolated_community_bus


def test_hidden_event_advances_same_authority_as_next_message(db_session):
    a = actor(db_session)
    room = chat.default_room(db_session,3442)
    chat._send_log.clear()
    first,_ = chat.persist_message(a,db_session,room.id,'one',None,'synthetic-one')
    chat.hide_message(a,db_session,first['id'],'synthetic')
    second,_ = chat.persist_message(a,db_session,room.id,'two',None,'synthetic-two')
    assert (first['room_seq'],second['room_seq']) == (1,3)
    assert db_session.get(ChatRoom,room.id).last_seq == 3
    page = chat.list_events(a,db_session,room.id,0,2)
    assert [x['seq'] for x in page['items']] == [1,2] and page['has_more']
    assert chat.list_events(a,db_session,room.id,2,2)['has_more'] is False


def test_paging_more_than_ten_thousand_has_no_missing_page(db_session):
    a = actor(db_session)
    room = chat.default_room(db_session,3442)
    db_session.execute(RoomEvent.__table__.insert(),[dict(room_id=room.id,seq=i,event_type='synthetic') for i in range(1,10002)])
    room.last_seq=10001
    db_session.commit()
    cursor, seen = 0, []
    while True:
        page=chat.list_events(a,db_session,room.id,cursor,500)
        seen += [x['seq'] for x in page['items']]
        cursor=page['through_seq']
        if not page['has_more']: break
    assert seen == list(range(1,10002))


def test_concurrent_hundred_messages_have_unique_authoritative_sequence(db_session):
    from concurrent.futures import ThreadPoolExecutor
    from app.core.db import SessionLocal
    a=actor(db_session)
    room=chat.default_room(db_session,3442)
    users=[a]+[actor(db_session,f'writer-{i}') for i in range(1,25)]
    room_id=room.id
    chat._send_log.clear()
    def send(i):
        with SessionLocal() as db:
            return chat.persist_message(users[i%25],db,room_id,f'message-{i}',None,f'concurrent-{i}')[0]['room_seq']
    with ThreadPoolExecutor(max_workers=8) as pool:
        sequences=list(pool.map(send,range(100)))
    assert sorted(sequences)==list(range(1,101))
    db_session.expire_all()
    assert db_session.get(ChatRoom,room_id).last_seq==100
    assert db_session.scalars(select(RoomEvent.seq).where(RoomEvent.room_id==room_id).order_by(RoomEvent.seq)).all()==list(range(1,101))


def test_http_event_bounds_and_ahead_cursor_ws_resets_to_zero(client,db_session):
    from app.auth.service import create_session
    from app.db.models import User
    a=actor(db_session)
    room=chat.default_room(db_session,3442)
    chat._send_log.clear()
    chat.persist_message(a,db_session,room.id,'one',None,'cursor-one')
    raw,_=create_session(db_session,db_session.get(User,a.user_id))
    db_session.commit()
    headers={'Authorization':f'Bearer {raw}'}
    for query in ['after_seq=-1','limit=0','limit=501']:
        assert client.get(f'/api/v1/rooms/{room.id}/events?{query}',headers=headers).status_code==422
    with client.websocket_connect(f'/ws?room_id={room.id}&last_event_seq=9999') as ws:
        ws.send_json({'type':'auth','token':raw})
        begin=ws.receive_json()
        assert begin['type']=='sync.begin' and begin['cursor_clamped'] is True
        event=ws.receive_json()
        assert event['type']=='event' and event['seq']==1
        end=ws.receive_json()
        assert end=={'type':'sync.end','through_seq':1,'has_more':False}


def test_send_frame_limit_and_object_validation(client,db_session):
    from app.auth.service import create_session
    from app.db.models import User
    from starlette.websockets import WebSocketDisconnect
    a=actor(db_session)
    room=chat.default_room(db_session,3442)
    raw,_=create_session(db_session,db_session.get(User,a.user_id))
    db_session.commit()
    with client.websocket_connect(f'/ws?room_id={room.id}') as ws:
        ws.send_json({'type':'auth','token':raw})
        while ws.receive_json()['type']!='sync.end': pass
        ws.send_json([])
        while True:
            frame=ws.receive_json()
            if frame['type']=='error': break
        assert frame['code']=='BAD_JSON'
        ws.send_text('x'*8193)
        with pytest.raises(WebSocketDisconnect) as caught:
            while True: ws.receive_json()
        assert caught.value.code==1009


def test_ws_sync_caps_at_ten_thousand_and_rest_completes(client,db_session):
    from app.auth.service import create_session
    from app.db.models import User
    a=actor(db_session)
    room=chat.default_room(db_session,3442)
    db_session.execute(RoomEvent.__table__.insert(),[
        dict(room_id=room.id,seq=i,event_type='synthetic') for i in range(1,10002)])
    room.last_seq=10001
    raw,_=create_session(db_session,db_session.get(User,a.user_id))
    db_session.commit()
    with client.websocket_connect(f'/ws?room_id={room.id}') as ws:
        ws.send_json({'type':'auth','token':raw})
        assert ws.receive_json()['high_water']==10001
        for expected in range(1,10001):
            frame=ws.receive_json()
            assert frame['type']=='event' and frame['seq']==expected
        assert ws.receive_json()=={'type':'sync.end','through_seq':10000,'has_more':True}
        page=client.get(f'/api/v1/rooms/{room.id}/events?after_seq=10000&limit=500',
                        headers={'Authorization':f'Bearer {raw}'}).json()
        assert [e['seq'] for e in page['items']]==[10001] and page['has_more'] is False


def test_commit_failure_publishes_nothing(db_session,monkeypatch):
    a=actor(db_session)
    room=chat.default_room(db_session,3442)
    calls=[]
    monkeypatch.setattr(chat,'_notify',lambda *args:calls.append(args))
    def fail(): raise RuntimeError('synthetic commit failure')
    monkeypatch.setattr(db_session,'commit',fail)
    chat._send_log.clear()
    with pytest.raises(RuntimeError,match='synthetic commit'):
        chat.persist_message(a,db_session,room.id,'unsaved',None,'commit-failure')
    db_session.rollback()
    assert calls==[]
    assert db_session.scalar(select(ChatMessage.id).where(ChatMessage.room_id==room.id)) is None
    assert db_session.get(ChatRoom,room.id).last_seq==0


def test_slow_consumer_is_cancelled_and_closed_at_five_seconds(monkeypatch):
    import asyncio,time
    from app.community import ws as module
    from starlette.websockets import WebSocketState
    class Socket:
        application_state=WebSocketState.CONNECTED
        def __init__(self): self.cancelled=False; self.code=None
        async def send_text(self,data):
            try: await asyncio.Future()
            except asyncio.CancelledError: self.cancelled=True; raise
        async def close(self,code): self.code=code; self.application_state=WebSocketState.DISCONNECTED
    async def valid(connection): return object()
    async def probe():
        socket=Socket()
        connection=module.Connection(socket,1,1,'synthetic',1)
        monkeypatch.setattr(module,'_require',valid)
        started=time.monotonic()
        assert await module._guarded_send(connection,{'type':'ping'}) is None
        assert 4.8<=time.monotonic()-started<6.5
        assert socket.cancelled and socket.code==1013
    asyncio.run(probe())


def test_revoke_cancels_inflight_business_send_before_close(monkeypatch):
    import asyncio
    from app.community import ws as module
    from starlette.websockets import WebSocketState
    class Socket:
        application_state=WebSocketState.CONNECTED
        def __init__(self): self.started=asyncio.Event(); self.cancelled=False; self.code=None
        async def send_text(self,data):
            if 'business' in data:
                self.started.set()
                try: await asyncio.Future()
                except asyncio.CancelledError: self.cancelled=True; raise
        async def close(self,code): self.code=code; self.application_state=WebSocketState.DISCONNECTED
    async def valid(connection): return object()
    async def probe():
        socket=Socket()
        connection=module.Connection(socket,1,1,'synthetic',1)
        monkeypatch.setattr(module,'_require',valid)
        sender=asyncio.create_task(module._guarded_send(connection,{'type':'business'}))
        await asyncio.wait_for(socket.started.wait(),1)
        try:
            await asyncio.wait_for(module._refuse(connection,{'type':'error'},4001),3)
            assert socket.cancelled and socket.code==4001
            assert await asyncio.wait_for(sender,1) is None
        finally:
            sender.cancel()
            await asyncio.gather(sender,return_exceptions=True)
    asyncio.run(probe())
