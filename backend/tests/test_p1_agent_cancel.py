"""Cancellation and confirmation serialize on the same user writer lock."""
from concurrent.futures import ThreadPoolExecutor
import threading
import uuid

import pytest
from sqlalchemy import select, func

from app.agent import runtime
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.db.models import AgentAction, StudyPlan, StudyTask, AuditLog, User
from app.knowledge.packages import actor_for
from tests.test_p1_correction import _ok, API


@pytest.mark.parametrize('winner',['cancel','confirm'])
def test_plan_cancel_confirm_race_has_one_terminal_state(client,owner_headers,monkeypatch,winner):
    action=_ok(client.post(API+'/agent/runs',json={'message':'帮我制定数据结构复习计划，每天90分钟'}))['action']
    with SessionLocal() as db: actor=actor_for(db,client.app.state.binding)
    arrived,release=threading.Event(),threading.Event()
    from app.core import db_locks
    original=db_locks.acquire_user_write_lock_in_tx
    def lock(db,user_id):
        original(db,user_id)
        if threading.current_thread().name.startswith('winner'):
            arrived.set()
            assert release.wait(10)
    monkeypatch.setattr(db_locks,'acquire_user_write_lock_in_tx',lock)
    def execute(kind):
        with SessionLocal() as db:
            # Deliberately retain an old pending identity-map object.
            stale=db.get(AgentAction,action['id']); assert stale is not None
            try:
                if kind=='cancel': result=runtime.cancel_action(actor,db,action['id'])
                else: result=runtime.confirm_action(actor,db,action['id'],action['preview_hash'],str(uuid.uuid4()))
                db.commit(); return result
            except AppError as exc:
                db.rollback(); return exc.code
    with ThreadPoolExecutor(max_workers=1,thread_name_prefix='winner') as first, ThreadPoolExecutor(max_workers=1,thread_name_prefix='loser') as second:
        f=first.submit(execute,winner)
        assert arrived.wait(3),'cancel must acquire the shared user lock before updating'
        g=second.submit(execute,'confirm' if winner=='cancel' else 'cancel')
        release.set(); one,two=f.result(15),g.result(15)
    with SessionLocal() as db:
        terminal=db.get(AgentAction,action['id'])
        plans=db.scalar(select(func.count()).select_from(StudyPlan))
        tasks=db.scalar(select(func.count()).select_from(StudyTask))
        audits=db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action=='agent.confirmed'))
        if winner=='cancel':
            assert terminal.status=='cancelled' and plans==tasks==audits==0 and two=='ACTION_CANCELLED'
        else:
            assert terminal.status=='succeeded' and two['action']['status']=='succeeded' and plans==audits==1
            assert tasks==len(action['preview']['plan']['tasks'])
    if winner=='confirm':
        key=str(uuid.uuid4())
        for current_key in (key,key,str(uuid.uuid4())):
            _ok(client.post(f"{API}/agent/actions/{action['id']}/confirm",json={'preview_hash':action['preview_hash']},headers={'X-Idempotency-Key':current_key}))
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(StudyPlan))==1
            assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action=='agent.confirmed'))==1
