"""M2-A real PG16/Redis/ARQ probe. Explicit synthetic database only; never pytest-collected."""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import os
from pathlib import Path
import sys
import threading
import time

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'backend'))


async def main(args):
    os.environ.update(DATABASE_URL=args.url,REDIS_URL=args.redis,FILE_STORAGE_ROOT=str(Path(args.evidence)/'pg-files'),
                      DEMO_MODE='false',MODEL_PROVIDER='mock',COOKIE_SECURE='false',ALLOWED_ORIGINS='http://testserver')
    import sqlalchemy as sa
    from arq import create_pool
    from arq.connections import RedisSettings
    from arq.worker import Worker
    from fastapi.testclient import TestClient
    from app.core.db import engine,SessionLocal,init_db
    from app.db.models import User,DocumentVersion,DocumentChunk,DocumentSection,DocumentCrossRef,IngestionTask,AuditLog
    from app.auth.service import Actor,hash_password
    from app.core.clock import clock
    from app.core.config import settings
    from app.knowledge import service
    from app.rag.ingest_worker import claim_task,ingest_document_version
    from app.worker import WorkerSettings
    from app.main import app

    assert engine.url.database.startswith('m2a_'), 'Only M2-A synthetic DB allowed'
    init_db()
    pool=await create_pool(RedisSettings.from_dsn(args.redis))
    result={}
    def account(db,name,role):
        user=User(username=name,password_hash=hash_password('Probe-Pass-2026!'),role=role,display_name=name,department='',grade='',status='active',school_id=3442)
        db.add(user); db.commit()
        return Actor(user.id,role,0,'active',name,name,'','',3442)
    def upload(db,a,content,title='PG probe',scope='personal',queued=True,filename='pg.txt'):
        return service.ingest_document(a,db,filename=filename,content=content,title=title,category='综合',scope=scope,document_id=None,
            publisher='probe',source_url='',published_at=None,effective_at=None,expires_at=None,departments=[],grades=[],dispatch_async=queued)
    def headers(client,name):
        client.cookies.clear()
        r=client.post('/api/v1/auth/login',json={'username':name,'password':'Probe-Pass-2026!'},headers={'Origin':'http://testserver'})
        assert r.status_code==200,r.text
        return {'Origin':'http://testserver','X-CSRF-Token':r.json()['csrf_token']}
    async def burst():
        worker_pool=await create_pool(RedisSettings.from_dsn(args.redis))
        w=Worker(functions=WorkerSettings.functions,redis_pool=worker_pool,burst=True,max_jobs=2,job_timeout=300,
                 poll_delay=.02,keep_result=60,handle_signals=False)
        w.ctx['retry_base_seconds']=.02
        try:
            await w.async_run()
        finally:
            # arq.close(handle_signals=False) refers to SIGUSR1, absent on Windows.
            # The loop has drained; close this probe-owned pool directly.
            await worker_pool.delete(w.health_check_key)
            await worker_pool.aclose()

    with SessionLocal() as db:
        a=account(db,'m2a-pg-student','student'); root=account(db,'m2a-pg-root','admin')
    # The API returns 202 before an actual ARQ worker consumes its queued job.
    with TestClient(app) as client:
        h=headers(client,a.username)
        r=client.post('/api/v1/personal-documents',files={'file':('async.txt','《PG规章》第三条，真实异步上传正文。'.encode())},headers=h)
        assert r.status_code==202 and r.json()['version']['build_state']=='queued',r.text
        tid=r.json()['task_id']
        with SessionLocal() as db:
            assert db.get(IngestionTask,tid).status=='queued'
        # Duplicate jobs have unique ARQ IDs: DB lease remains the final gate.
        await pool.enqueue_job('ingest_document_version',tid,_job_id=f'm2a-duplicate:{tid}:a')
        await pool.enqueue_job('ingest_document_version',tid,_job_id=f'm2a-duplicate:{tid}:b')
        ping=await pool.enqueue_job('ping')
        await burst()
        assert (await ping.result(timeout=5))['pong'] is True
        with SessionLocal() as db:
            t=db.get(IngestionTask,tid); v=db.get(DocumentVersion,t.version_id)
            assert t.status=='succeeded' and t.attempt==1 and v.status=='ready'
            assert db.query(DocumentSection).filter_by(version_id=v.id).count()>0
            assert db.query(DocumentChunk).filter_by(version_id=v.id).count()==v.chunk_count
            result['http_real_arq']={'task_id':tid,'attempt':t.attempt,'status':t.status,'version':v.status,'chunks':v.chunk_count,'duplicate_jobs':2,'ping':True}

        # Two real PG connections race on the frozen conditional UPDATE.
        with SessionLocal() as db:
            r2=upload(db,a,b'concurrent lease probe')
        gate=threading.Barrier(2)
        def contender():
            with SessionLocal() as db:
                gate.wait(timeout=5)
                return claim_task(db,r2['task_id'])
        with ThreadPoolExecutor(max_workers=2) as executor:
            tokens=list(executor.map(lambda _:contender(),range(2)))
        assert sum(x is not None for x in tokens)==1
        with SessionLocal() as db:
            task=db.get(IngestionTask,r2['task_id']); assert task.attempt==1
            assert service._build(task.version_id,task.id,db,lease=next(t for t in tokens if t),worker=True)
        result['concurrent_claim']={'granted':1,'rejected':1,'attempt':1}

        # Real Redis retry scheduling exercises ARQ Retry, not a synthetic loop.
        with SessionLocal() as db:
            r3=upload(db,root,'ARQ retryable embedding fault, 依据《PG规章》第三条。'.encode(),scope='campus')
        original=service.provider.embed
        failed_attempts=[]
        def fail(_):
            with SessionLocal() as observed:
                task=observed.get(IngestionTask,r3['task_id'])
                failed_attempts.append({'attempt':task.attempt,'status':task.status,'stage':task.stage})
            raise RuntimeError('private absolute/path never exposed')
        service.provider.embed=fail
        try:
            await burst()
        finally:
            service.provider.embed=original
        with SessionLocal() as db:
            t=db.get(IngestionTask,r3['task_id'])
            assert t.status=='dead_letter' and t.attempt==3,(t.status,t.attempt)
            assert [x['attempt'] for x in failed_attempts]==[1,2,3],failed_attempts
            assert 'private' not in t.error_message and 'RETRY_LIMIT' in t.error_message
            assert db.scalar(sa.select(AuditLog.id).where(AuditLog.action=='document.dead_letter',AuditLog.target_id==t.version_id))
        h=headers(client,root.username)
        listing=client.get('/api/v1/admin/tasks?status=dead_letter',headers=h)
        assert listing.status_code==200
        item=next(x for x in listing.json()['items'] if x['id']==r3['task_id'])
        assert item['can_retry'] and item['is_dead_letter']
        retry=client.post(f"/api/v1/admin/tasks/{r3['task_id']}/retry",headers={**h,'X-Idempotency-Key':'m2a-pg-retry'})
        assert retry.status_code==202,retry.text
        await burst()
        repeat=client.post(f"/api/v1/admin/tasks/{r3['task_id']}/retry",headers={**h,'X-Idempotency-Key':'m2a-pg-retry'})
        assert repeat.status_code==202 and repeat.json()==retry.json()
        with SessionLocal() as db:
            t=db.get(IngestionTask,r3['task_id']); assert t.status=='succeeded' and t.attempt==1
            result['arq_retry_dlq_replay']={'automatic_attempts':3,'observed_failures':failed_attempts[:3],'manual_attempts':1,'idempotent':True}

        # Fault after an old hierarchy exists: all old rows survive.
        with SessionLocal() as db:
            t=db.get(IngestionTask,r3['task_id']); vid=t.version_id
            old={cls.__name__:[x.id for x in db.scalars(sa.select(cls).where(getattr(cls,'from_version_id' if cls is DocumentCrossRef else 'version_id')==vid))] for cls in (DocumentSection,DocumentChunk,DocumentCrossRef)}
            t.status='failed'; db.commit()
            service.provider.embed=fail
            settings.redis_url=''
            try:
                try: service.retry_task(root,db,t)
                except Exception: pass
            finally:
                service.provider.embed=original; settings.redis_url=args.redis
            new={cls.__name__:[x.id for x in db.scalars(sa.select(cls).where(getattr(cls,'from_version_id' if cls is DocumentCrossRef else 'version_id')==vid))] for cls in (DocumentSection,DocumentChunk,DocumentCrossRef)}
            assert old==new and all(old.values()),old
        retry=client.post(f'/api/v1/admin/versions/{vid}/retry',headers=h)
        assert retry.status_code==202,retry.text
        await burst()
        result['version_retry_and_atomic_failure']={'old_rows_unchanged':old,'route_status':202}

        # PG row-lock privacy races for each deletion entry point.
        for privacy in (False,True):
            with SessionLocal() as db:
                rr=upload(db,a,f'Privacy race {privacy}'.encode())
            entered=threading.Event(); resume=threading.Event()
            def block(texts):
                entered.set(); assert resume.wait(15); return original(texts)
            service.provider.embed=block
            with ThreadPoolExecutor(max_workers=1) as executor:
                future=executor.submit(lambda:asyncio.run(ingest_document_version({},rr['task_id'])))
                assert entered.wait(10)
                hh=headers(client,a.username)
                if privacy:
                    deleted=client.post('/api/v1/privacy/delete-request',json={'confirm':True,'password':'Probe-Pass-2026!','scopes':['personal_documents']},headers=hh)
                else:
                    deleted=client.delete(f"/api/v1/personal-documents/{rr['document']['id']}",headers=hh)
                resume.set(); future.result(timeout=15)
            service.provider.embed=original
            assert deleted.status_code==200,deleted.text
            with SessionLocal() as db:
                task=db.get(IngestionTask,rr['task_id']); assert task.status=='canceled'
                for cls in (DocumentSection,DocumentChunk,DocumentCrossRef):
                    attr=getattr(cls,'from_version_id' if cls is DocumentCrossRef else 'version_id')
                    assert not db.scalar(sa.select(cls.id).where(attr==task.version_id))
            result[f'pg_privacy_race_{privacy}']={'status':'canceled','artifact_rows':0}
        # Real PG lease takeover: a stale failure must leave the new owner intact.
        with SessionLocal() as db:
            rr=upload(db,a,b'PG stale lease takeover')
            old=claim_task(db,rr['task_id'])
            task=db.get(IngestionTask,rr['task_id'])
            task.lease_expires_at=clock.now().replace(tzinfo=None)-timedelta(seconds=1)
            db.commit()
        with SessionLocal() as successor:
            new=claim_task(successor,rr['task_id'])
            assert new and new!=old
        with SessionLocal() as stale:
            assert not service._fail(stale,rr['task_id'],old,'stale worker error')
        with SessionLocal() as db:
            task=db.get(IngestionTask,rr['task_id'])
            version=db.get(DocumentVersion,task.version_id)
            assert task.status=='running' and task.lease_token==new and task.attempt==2
            assert version.status=='processing'
            assert service._build(task.version_id,task.id,db,lease=new,worker=True)
        result['pg_stale_lease_failure']={'new_owner_preserved':True,'attempt':2,'old_fail_changed_rows':0}
        # A real ARQ job for a valid but text-free PDF dies on its first attempt.
        from io import BytesIO
        from pypdf import PdfWriter
        writer=PdfWriter(); writer.add_blank_page(width=600,height=800)
        raw=BytesIO(); writer.write(raw)
        with SessionLocal() as db:
            scanned=upload(db,root,raw.getvalue(),scope='campus',filename='scan.pdf')
        await burst()
        with SessionLocal() as db:
            task=db.get(IngestionTask,scanned['task_id'])
            version=db.get(DocumentVersion,task.version_id)
            assert task.status=='dead_letter' and task.attempt==1
            assert version.status=='failed' and version.needs_ocr
            assert 'OCR_REQUIRED' in task.error_message
        result['arq_scan_permanent']={'attempt':1,'status':'dead_letter','needs_ocr':True}
    await pool.aclose()
    engine.dispose()
    Path(args.evidence,'f6-f8-pg-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('--url',required=True); parser.add_argument('--redis',required=True); parser.add_argument('--evidence',required=True)
    asyncio.run(main(parser.parse_args()))
