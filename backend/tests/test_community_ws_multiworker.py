"""Transport-independent worker fanout and atomic admission contracts."""
from app.core.redis_bus import MemoryBus
from backend.tests.test_community_feed_and_presence import isolated_community_bus


def test_atomic_chat_rate_limit_is_shared_by_senders():
    bus=MemoryBus()
    assert [bus.chat_accept(7,11,100) for _ in range(6)] == [True,True,True,True,True,False]
    assert bus.chat_accept(7,11,110)


def test_subscription_unsubscribe_prevents_late_worker_delivery():
    bus=MemoryBus()
    received=[]
    handler=received.append
    bus.subscribe('community:room:1',handler)
    bus.publish('community:room:1',{'seq':1})
    bus.unsubscribe('community:room:1',handler)
    bus.publish('community:room:1',{'seq':2})
    assert len(received)==1


def test_admin_disable_revokes_persisted_sessions_and_live_socket(client,db_session):
    from backend.tests.test_community_feed_and_presence import actor
    from app.auth.service import hash_password,create_session
    from app.db.models import User,UserSession
    from app.community import service as chat
    from sqlalchemy import select
    from fastapi.testclient import TestClient
    from app.main import app
    from starlette.websockets import WebSocketDisconnect
    import pytest
    a=actor(db_session)
    user=db_session.get(User,a.user_id)
    raw,_=create_session(db_session,user)
    admin=User(username='synthetic-admin',password_hash=hash_password('synthetic-pass-2026'),role='admin')
    db_session.add(admin)
    db_session.commit()
    room=chat.default_room(db_session,3442)
    response=client.post('/api/v1/auth/login',json={'username':admin.username,'password':'synthetic-pass-2026'},headers={'Origin':'http://testserver'})
    headers={'Origin':'http://testserver','X-CSRF-Token':response.json()['csrf_token']}
    with TestClient(app) as student:
        with student.websocket_connect(f'/ws?room_id={room.id}') as ws:
            ws.send_json({'type':'auth','token':raw})
            while ws.receive_json()['type']!='sync.end': pass
            response=client.patch(f'/api/v1/admin/users/{user.id}',json={'status':'disabled'},headers=headers)
            assert response.status_code==200
            with pytest.raises(WebSocketDisconnect) as caught:
                while True: ws.receive_json()
            assert caught.value.code==4001
    db_session.expire_all()
    assert db_session.get(User,user.id).status=='disabled'
    assert all(s.revoked_at is not None for s in db_session.scalars(select(UserSession).where(UserSession.user_id==user.id)))


def test_http_publish_failure_is_reconciled_without_later_message(client,db_session,monkeypatch):
    from backend.tests.test_community_feed_and_presence import actor
    from app.auth.service import create_session
    from app.db.models import User
    from app.community import service as chat,ws as module
    import asyncio,time
    a=actor(db_session)
    room=chat.default_room(db_session,3442)
    raw,_=create_session(db_session,db_session.get(User,a.user_id))
    db_session.commit()
    # Simulates lost local and cross-worker hints. Only periodic DB reconciliation can deliver.
    monkeypatch.setattr(module,'notify_room_event',lambda *args:None)
    monkeypatch.setattr(module.settings,'ws_reconcile_interval_seconds',1)
    with client.websocket_connect(f'/ws?room_id={room.id}') as ws:
        ws.send_json({'type':'auth','token':raw})
        while ws.receive_json()['type']!='sync.end': pass
        response=client.post(f'/api/v1/rooms/{room.id}/messages',headers={'Authorization':f'Bearer {raw}'},
            json={'text':'durable without hints','client_message_id':'reconcile-synthetic'})
        assert response.status_code==200
        started=time.monotonic()
        while True:
            frame=ws.receive_json()
            if frame['type']=='event': break
        assert frame['event']['message']['content']=='durable without hints'
        assert time.monotonic()-started<5


def test_two_runtimes_receive_room_hint_and_revoke_thread_bridge(monkeypatch):
    import asyncio,json,threading
    from app.community import ws as module
    CommunityRuntime=module.CommunityRuntime
    async def probe():
        revocations=[]
        async def record(payload,loop):
            revocations.append((payload,loop))
        monkeypatch.setattr(module,'_revoke',record)
        first=CommunityRuntime(asyncio.get_running_loop())
        second=CommunityRuntime(asyncio.get_running_loop())
        first.subscribe_room(99)
        second.subscribe_room(99)
        first.bus.subscribe('community:revoke:user',first.handler)
        second.bus.subscribe('community:revoke:user',second.handler)
        def publish():
            first.bus.publish('community:room:99',{'origin':'another-worker','room_id':99,'seq':1})
            first.bus.publish('community:revoke:user',{'origin':'another-worker','user_id':7,'reason':'session'})
        thread=threading.Thread(target=publish)
        thread.start()
        await asyncio.to_thread(thread.join)
        try:
            for runtime in (first,second):
                hint=await asyncio.wait_for(runtime.queue.get(),1)
                assert hint['seq']==1
                assert runtime.queue.empty()
            await asyncio.sleep(0)
            assert len(revocations)==2
            assert all(p['reason']=='session' and loop is first.loop for p,loop in revocations)
        finally:
            for runtime in (first,second):
                runtime.unsubscribe_room(99)
                runtime.bus.unsubscribe('community:revoke:user',runtime.handler)
    asyncio.run(probe())


def test_memory_transport_reports_degraded(monkeypatch):
    from app.core import redis_bus
    from app.community import ws
    monkeypatch.setattr(redis_bus,'_bus_singleton',MemoryBus())
    assert ws.bus_ready() is False


def test_redis_primitives_use_single_atomic_eval_and_scoped_keys():
    from app.core.redis_bus import RedisBus,CHAT_LUA,LEASE_LUA,COUNT_LUA,FOCUS_LUA,REVOKE_FOCUS_LUA
    class Client:
        def __init__(self): self.calls=[]
        def eval(self,*args): self.calls.append(args); return 1
    client=Client()
    bus=RedisBus(client,'synthetic')
    assert bus.chat_accept(7,11,100)
    assert client.calls.pop()==(CHAT_LUA,1,'rl:chat:7:11',100,10,5)
    bus.presence_touch(11,'tab',7,100)
    assert client.calls.pop()==(LEASE_LUA,1,'community:presence:room:11',100,90,'7:tab')
    assert bus.presence_count(11,101)==1
    assert client.calls.pop()==(COUNT_LUA,1,'community:presence:room:11',101)
    assert bus.focus_touch(9,7,3442,100)
    assert client.calls.pop()==(FOCUS_LUA,3,'focus:revoked:9','focus:online:global','focus:online:school:3442',100,'7:9')
    bus.focus_revoke(9,7,3442,100)
    assert client.calls.pop()==(REVOKE_FOCUS_LUA,3,'focus:revoked:9','focus:online:global','focus:online:school:3442','7:9')
