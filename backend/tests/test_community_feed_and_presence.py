"""Explicit sharing, identity projection, leases and invalidation using private data."""
from datetime import date
import pytest
from sqlalchemy import select
from app.auth.service import Actor
from app.community import service as chat
from app.core.errors import AppError
from app.db.models import User, School, DailyCheckin, FeedShare, ChatRoom


@pytest.fixture(autouse=True)
def isolated_community_bus(monkeypatch):
    from app.core import redis_bus
    monkeypatch.setattr(redis_bus,'_bus_singleton',redis_bus.MemoryBus())


def actor(db, name='synthetic', school_id=3442):
    if db.get(School, school_id) is None:
        db.add(School(id=school_id, code=str(school_id), name=f'Synthetic {school_id}', province='', city=''))
        db.flush()
    user = User(username=name, password_hash='synthetic', role='student', school_id=school_id, display_name=name, department='private department')
    db.add(user)
    db.commit()
    return Actor(user.id, 'student', 0, 'active', name, name, user.department, '', school_id)


def test_orphan_is_never_claimed_and_four_rooms_are_idempotent(db_session):
    a = actor(db_session)
    orphan = ChatRoom(name='学习交流室', description='重庆文理学院学生的学习讨论室（演示环境）', room_kind='campus')
    db_session.add(orphan)
    db_session.commit()
    room = chat.default_room(db_session, 3442)
    assert room.id != orphan.id and orphan.school_id is None
    assert len(chat.ensure_community_rooms(db_session, 3442)) == 4
    assert len(chat.ensure_community_rooms(db_session, 3442)) == 4
    with pytest.raises(AppError) as error:
        chat.list_messages(a, db_session, orphan.id, None)
    assert error.value.status_code == 404


def test_feed_anonymity_retraction_and_moderator_hide_allow_new_version(db_session):
    a = actor(db_session)
    other = actor(db_session, 'viewer')
    checkin = DailyCheckin(user_id=a.user_id, local_date=date(2026,12,1), note='private note', share_note=True)
    db_session.add(checkin)
    db_session.commit()
    rooms = chat.ensure_community_rooms(db_session,3442)
    assert db_session.scalar(select(FeedShare.id)) is None
    result = chat.share_checkin(a, db_session, checkin.id, 'national', 'Shared text', True)
    assert result['message']['scope'] == 'national'
    assert result['message']['checkin_id'] == checkin.id and result['message']['is_self'] is True
    message_id = result['message']['id']
    public = chat.list_messages(other, db_session, result['message']['room_id'], None)['items'][0]
    assert public['sender'] == {'id':0,'name':'某位自习同学','department':''}
    assert public['checkin_id'] is None and public['is_self'] is False
    assert 'scope' not in public
    assert public['client_message_id'].startswith('feed:') and len(public['client_message_id']) == 37
    assert chat.share_checkin(a,db_session,checkin.id,'national','Ignored',False)['replayed']
    chat.hide_message(a, db_session, message_id, 'moderation')
    row = db_session.scalar(select(FeedShare).where(FeedShare.message_id==message_id))
    assert row.hidden_at is not None and row.retracted_at is None
    hidden_public = chat.list_messages(other, db_session, result['message']['room_id'], None)['items'][0]
    assert hidden_public['hidden'] is True and 'scope' not in hidden_public
    assert hidden_public['checkin_id'] is None and hidden_public['is_self'] is False
    assert all('scope' not in event['message'] for event in chat.list_events(
        other, db_session, result['message']['room_id'], 0)['items'])
    second = chat.share_checkin(a,db_session,checkin.id,'national','Again',True)
    assert second['message']['scope'] == 'national'
    assert second['message']['checkin_id'] == checkin.id and second['message']['is_self'] is True
    assert second['message']['id'] != message_id
    assert db_session.scalar(select(FeedShare.share_version).where(FeedShare.message_id==second['message']['id'])) == 2
    chat.retract_checkin(a,db_session,checkin.id,'national')
    assert db_session.scalar(select(FeedShare).where(FeedShare.message_id==second['message']['id'])).retracted_at is not None


def test_memory_leases_dedupe_and_revoked_focus_cannot_be_resurrected():
    from app.core.redis_bus import MemoryBus
    bus = MemoryBus()
    bus.presence_touch(1,'connection-a',7,100)
    bus.presence_touch(1,'connection-b',7,100)
    assert bus.presence_count(1,101) == 1
    assert bus.presence_count(1,191) == 0
    assert bus.focus_touch(9,7,3442,100)
    assert bus.focus_count(3442,101) == 1
    bus.focus_revoke(9,7,3442,101)
    assert bus.focus_touch(9,7,3442,102) is False
    assert bus.focus_count(None,102) == 0


def test_focus_heartbeat_is_explicit_and_pause_revokes_lease(client,db_session):
    from app.study import focus
    from app.core.redis_bus import get_bus
    a=actor(db_session)
    view=focus.start_focus(a,db_session,25,None,None)
    db_session.commit()
    bus=get_bus()
    assert bus.focus_count(None,focus.clock.now().timestamp())==0
    assert focus.heartbeat(a,db_session,view['id'],True)['active']
    assert bus.focus_count(None,focus.clock.now().timestamp())==1
    focus.transition(a,db_session,view['id'],'pause',view['version'])
    db_session.commit()
    assert bus.focus_count(None,focus.clock.now().timestamp())==0
    assert focus.heartbeat(a,db_session,view['id'],True)['active'] is False


def test_feed_entry_guards_and_restricted_share(db_session):
    from app.db.models import ChatRestriction
    a=actor(db_session)
    rooms=chat.ensure_community_rooms(db_session,3442)
    room=next(r for r in rooms if r.room_kind=='campus_feed')
    for reply,status,code in [(None,403,'FORBIDDEN'),(1,400,'INVALID_ACTION')]:
        with pytest.raises(AppError) as caught:
            chat.persist_message(a,db_session,room.id,'forbidden',reply,'synthetic-id')
        assert (caught.value.status_code,caught.value.code)==(status,code)
    checkin=DailyCheckin(user_id=a.user_id,local_date=date(2026,12,1))
    db_session.add(checkin)
    db_session.add(ChatRestriction(user_id=a.user_id,created_by=a.user_id,reason='synthetic'))
    db_session.commit()
    with pytest.raises(AppError) as caught:
        chat.share_checkin(a,db_session,checkin.id,'campus','text',False)
    assert caught.value.status_code==403


def test_readiness_requires_configured_redis_and_pubsub(client,monkeypatch):
    from app.core.config import settings
    from app.community import ws
    monkeypatch.setattr(settings,'redis_url','redis://synthetic.invalid:6379/0')
    monkeypatch.setattr(ws,'bus_ready',lambda:False)
    assert client.get('/health/ready').status_code==503


def test_worker_max_jobs_validation_and_runtime_settings():
    from app.core.config import Settings,settings
    from app.worker import WorkerSettings
    from pydantic import ValidationError
    assert WorkerSettings.max_jobs==settings.worker_max_jobs
    assert Settings(_env_file=None,worker_max_jobs=4).worker_max_jobs==4
    for value in (0,5):
        with pytest.raises(ValidationError): Settings(_env_file=None,worker_max_jobs=value)


def test_study_privacy_retracts_feed_before_checkin_delete(client,db_session):
    from app.auth.service import create_session,hash_password
    from app.db.models import ChatMessage,RoomEvent
    a=actor(db_session)
    user=db_session.get(User,a.user_id)
    user.password_hash=hash_password('synthetic-private-pass')
    checkin=DailyCheckin(user_id=user.id,local_date=date(2026,12,1),note='private')
    db_session.add(checkin)
    db_session.commit()
    shared=chat.share_checkin(a,db_session,checkin.id,'campus','shared',True)
    raw,_=create_session(db_session,user)
    db_session.commit()
    response=client.post('/api/v1/privacy/delete-request',headers={'Authorization':f'Bearer {raw}'},
        json={'password':'synthetic-private-pass','confirm':True,'scopes':['study']})
    assert response.status_code==200,response.text
    db_session.expire_all()
    share=db_session.scalar(select(FeedShare).where(FeedShare.message_id==shared['message']['id']))
    message=db_session.get(ChatMessage,share.message_id)
    assert share.retracted_at is not None and share.checkin_id is None
    assert message.hidden and message.hidden_reason=='privacy_deleted'
    assert db_session.scalar(select(RoomEvent.seq).where(RoomEvent.message_id==message.id,
        RoomEvent.event_type=='message.hidden'))==2


def test_school_switch_rejects_stale_heartbeat_from_old_school(client,db_session,monkeypatch):
    from app.auth.service import create_session
    from app.study import focus
    from app.core.redis_bus import get_bus
    a=actor(db_session)
    actor(db_session,'other-school',3443)
    view=focus.start_focus(a,db_session,25,None,None)
    db_session.commit()
    bus=get_bus()
    assert focus.heartbeat(a,db_session,view['id'],True)['active']
    raw,_=create_session(db_session,db_session.get(User,a.user_id))
    db_session.commit()
    response=client.patch('/api/v1/settings/profile',json={'school_id':3443},
        headers={'Authorization':f'Bearer {raw}'})
    assert response.status_code == 422, response.text
    assert bus.focus_count(3442, focus.clock.now().timestamp()) == 1
    # Only a trusted reassignment can change the account's school.
    focus.revoke_user_focus(db_session, a.user_id, 3442)
    db_session.get(User, a.user_id).school_id = 3443
    db_session.commit()
    assert bus.focus_count(3442,focus.clock.now().timestamp())==0
    result=focus.heartbeat(a,db_session,view['id'],True)
    assert result['active'] is False
    assert bus.focus_count(3442,focus.clock.now().timestamp())==0
    # Beyond the short Redis tombstone, the DB school guard still rejects a request
    # that authenticated before the school change (including stale identity maps).
    from datetime import timedelta
    later=focus.clock.now()+timedelta(seconds=6)
    monkeypatch.setattr(focus.clock,'now',lambda:later)
    result=focus.heartbeat(a,db_session,view['id'],True)
    assert result['active'] is False and result['revoked'] is True
    assert bus.focus_count(3442,later.timestamp())==0


def test_seed_creates_four_scoped_rooms_and_is_idempotent(db_session):
    from app.db.seed import seed_demo_data
    from app.db.models import ChatMessage
    seed_demo_data()
    rows=db_session.scalars(select(ChatRoom)).all()
    assert {(r.room_kind,r.school_id) for r in rows}=={
        ('campus',3442),('campus_feed',3442),('national',None),('national_feed',None)}
    assert db_session.scalar(select(FeedShare.id)) is None
    room_ids={r.id for r in rows}
    count=len(db_session.scalars(select(ChatMessage)).all())
    seed_demo_data()
    assert {r.id for r in db_session.scalars(select(ChatRoom))}==room_ids
    assert len(db_session.scalars(select(ChatMessage)).all())==count
