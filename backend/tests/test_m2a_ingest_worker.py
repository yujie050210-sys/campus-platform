"""Real DB state machine and privacy races, with fault injection at external work."""
import asyncio
from datetime import timedelta
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from arq import Retry
from sqlalchemy import select

from tests.owner_support import Actor
from app.auth.service import hash_password
from app.core.clock import clock
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.db.models import Document, DocumentVersion, DocumentChunk, IngestionTask, User
from app.knowledge import service

PASSWORD='M2a-Probe-2026!'


def actor(db,name='m2a-alice',role='student'):
    user=User(username=name,password_hash=hash_password(PASSWORD),role=role,display_name=name,department='',grade='',status='active', school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(user); db.commit()
    return Actor(user.id,role,0,'active',name,name,'','',3442)


def upload(db,a,content=b'Course policy text for M2A.',**kw):
    params=dict(filename='probe.txt',content=content,title='M2A probe',category='综合',scope='personal',document_id=None,publisher='probe',source_url='',published_at=None,effective_at=None,expires_at=None,departments=[],grades=[])
    params.update(kw)
    return service.ingest_document(a,db,**params)


def login(client,a):
    from tests.owner_support import login_headers
    return login_headers(client, a)


@pytest.fixture
def queue_mode(monkeypatch):
    monkeypatch.setattr(settings,'redis_url','redis://127.0.0.1:1/0')
    # ARQ is exercised against real Redis in the separate PG probe; unit tests
    # replace only external delivery, preserving real validation/DB/build behavior.
    monkeypatch.setattr(service,'_enqueue_task',lambda task_id: None,raising=False)


def test_sync_upload_builds_hierarchy_and_version_v2(db_session):
    a=actor(db_session); r=upload(db_session,a)
    assert r['version']['status']=='ready' and r['version']['build_state']=='succeeded'
    assert r['task']['status']=='succeeded' and r['task']['attempt']==1
    assert db_session.get(DocumentVersion,r['version']['id']).parser_version=='v2'
    c=db_session.scalar(select(DocumentChunk).where(DocumentChunk.version_id==r['version']['id']))
    from app.db.models import DocumentSection
    parent=db_session.get(DocumentSection,c.section_id)
    assert parent.content[c.span_start:c.span_end]==c.content


def test_three_http_upload_entries_switch_to_202(client,db_session,queue_mode):
    student=actor(db_session); admin=actor(db_session,'m2a-root','admin')
    h=login(client,student)
    p=client.post('/api/v1/personal-documents',files={'file':('p.txt',b'personal queued')},headers=h)
    assert p.status_code==202 and p.json()['task']['attempt']==0
    h=login(client,admin)
    c=client.post('/api/v1/admin/documents',files={'file':('c.txt',b'campus queued')},data={'title':'Campus'},headers=h)
    assert c.status_code==202,c.text
    v=client.post(f"/api/v1/admin/documents/{c.json()['document']['id']}/versions",files={'file':('v.txt',b'campus second queued')},headers=h)
    assert v.status_code==202,v.text
    assert all(r.json()['version']['build_state']=='queued' and r.json()['task_id']>0 for r in (p,c,v))


def test_personal_task_owner_only_and_admin_generic_404(client,db_session,queue_mode):
    a=actor(db_session); b=actor(db_session,'m2a-bob'); root=actor(db_session,'m2a-root','admin')
    r=upload(db_session,a,dispatch_async=True); url=f"/api/v1/personal-documents/tasks/{r['task_id']}"
    assert client.get(url,headers=login(client,a)).status_code==200
    for user in (b,root):
        h=login(client,user)
        got=client.get(url,headers=h); missing=client.get('/api/v1/personal-documents/tasks/999999',headers=h)
        assert got.status_code==missing.status_code==404
        assert {k:v for k,v in got.json().items() if k!='request_id'}=={k:v for k,v in missing.json().items() if k!='request_id'}


def test_dispatch_failure_stays_202_attempt_zero(client,db_session,monkeypatch):
    a=actor(db_session)
    monkeypatch.setattr(settings,'redis_url','redis://127.0.0.1:1/0')
    h=login(client,a)
    r=client.post('/api/v1/personal-documents',files={'file':('bad-redis.txt',b'Unreachable redis test')},headers=h)
    assert r.status_code==202,r.text
    task=r.json()['task']
    assert task['status']=='failed' and task['attempt']==0
    assert task['error_message'].startswith('DISPATCH_FAILED: ')


def test_duplicate_lease_claim_runs_only_once(db_session,queue_mode):
    from app.rag.ingest_worker import claim_task
    r=upload(db_session,actor(db_session),dispatch_async=True); tid=r['task_id']
    token=claim_task(db_session,tid)
    assert token and claim_task(db_session,tid) is None
    task=db_session.get(IngestionTask,tid); db_session.refresh(task)
    assert task.attempt==1 and task.status=='running'


def test_manual_retry_reuses_version_task_and_rejects_other_active_task(db_session,queue_mode):
    a=actor(db_session,'m2a-root','admin')
    r=upload(db_session,a,scope='campus',dispatch_async=True)
    failed=db_session.get(IngestionTask,r['task_id'])
    failed.status='failed'; failed.attempt=3
    active=IngestionTask(version_id=failed.version_id,status='running',stage='index',attempt=1,progress=.8,lease_token='other-worker')
    db_session.add(active); db_session.commit()
    with pytest.raises(AppError) as caught:
        service.retry_task(a,db_session,failed)
    assert caught.value.code=='TASK_RUNNING'
    db_session.expire_all()
    assert db_session.get(IngestionTask,failed.id).status=='failed'
    assert db_session.get(IngestionTask,active.id).status=='running'
    assert db_session.query(IngestionTask).filter_by(version_id=failed.version_id).count()==2


def test_retry_backoff_to_third_attempt_dead_letter(db_session,queue_mode,monkeypatch):
    from app.rag.ingest_worker import ingest_document_version
    r=upload(db_session,actor(db_session),dispatch_async=True); tid=r['task_id']
    def fail(_):
        raise RuntimeError('secret/path must never be exposed')
    monkeypatch.setattr(service.provider,'embed',fail)
    for attempt in (1,2):
        with pytest.raises(Retry) as caught:
            asyncio.run(ingest_document_version({'retry_base_seconds':.01},tid))
        assert caught.value.defer_score==int(.01*2**(attempt-1)*1000)
        db_session.expire_all(); t=db_session.get(IngestionTask,tid)
        assert t.attempt==attempt and t.status=='queued' and t.lease_token is None
    result=asyncio.run(ingest_document_version({'retry_base_seconds':.01},tid))
    db_session.expire_all(); t=db_session.get(IngestionTask,tid)
    assert t.attempt==3 and t.status=='dead_letter' and result['status']=='dead_letter'
    assert 'secret/path' not in t.error_message and 'RETRY_LIMIT' in t.error_message


def test_pure_scan_dead_letter_on_first_attempt_and_needs_ocr(db_session,queue_mode,tmp_path):
    from pypdf import PdfWriter
    from app.rag.ingest_worker import ingest_document_version
    writer=PdfWriter(); writer.add_blank_page(width=600,height=800)
    p=tmp_path/'scan.pdf'; writer.write(p)
    r=upload(db_session,actor(db_session),content=p.read_bytes(),filename='scan.pdf',dispatch_async=True)
    asyncio.run(ingest_document_version({},r['task_id']))
    db_session.expire_all(); t=db_session.get(IngestionTask,r['task_id']); v=db_session.get(DocumentVersion,t.version_id)
    assert t.status=='dead_letter' and t.attempt==1 and v.needs_ocr and v.status=='failed'


def test_embedding_failure_retains_old_artifacts_then_manual_retry(db_session,monkeypatch):
    a=actor(db_session,'m2a-root','admin'); r=upload(db_session,a,scope='campus')
    tid=r['task_id']; before=db_session.scalars(select(DocumentChunk.id).where(DocumentChunk.version_id==r['version']['id'])).all()
    t=db_session.get(IngestionTask,tid); t.status='failed'; t.attempt=3; db_session.commit()
    original=service.provider.embed
    def fail(_): raise RuntimeError('embedding unavailable')
    monkeypatch.setattr(service.provider,'embed',fail)
    with pytest.raises(AppError): service.retry_task(a,db_session,t)
    assert db_session.scalars(select(DocumentChunk.id).where(DocumentChunk.version_id==r['version']['id'])).all()==before
    monkeypatch.setattr(service.provider,'embed',original)
    result=service.retry_build(a,db_session,r['version']['id'])
    assert result['status']=='ready'
    db_session.refresh(t); assert t.attempt==1 and t.status=='succeeded'


def test_stale_worker_failure_cannot_override_new_lease(db_session,queue_mode):
    from app.rag.ingest_worker import claim_task
    r=upload(db_session,actor(db_session),dispatch_async=True); tid=r['task_id']
    old=claim_task(db_session,tid)
    t=db_session.get(IngestionTask,tid); t.lease_expires_at=clock.now().replace(tzinfo=None)-timedelta(seconds=1); db_session.commit()
    new=claim_task(db_session,tid)
    assert new and new!=old
    assert not service._fail(db_session,tid,old,'old error')
    db_session.expire_all(); t=db_session.get(IngestionTask,tid)
    assert t.status=='running' and t.lease_token==new and t.attempt==2


@pytest.mark.parametrize('privacy',[False,True])
def test_privacy_delete_cancels_queued_and_clears_all_artifacts(client,db_session,queue_mode,privacy):
    from app.db.models import DocumentSection, DocumentCrossRef
    a=actor(db_session); r=upload(db_session,a,content='依照《课程规章》第三条执行。'.encode())
    tid=r['task_id']; t=db_session.get(IngestionTask,tid); t.status='queued'; t.lease_token='old'; db_session.commit()
    h=login(client,a)
    if privacy:
        response=client.post('/api/v1/privacy/delete-request',json={'confirm':True,'scopes':['personal_documents']},headers=h)
    else:
        response=client.delete(f"/api/v1/personal-documents/{r['document']['id']}",headers=h)
    assert response.status_code==200,response.text
    db_session.expire_all(); t=db_session.get(IngestionTask,tid)
    assert t.status=='canceled' and t.lease_token is None and t.lease_expires_at is None
    for model in (DocumentCrossRef,DocumentChunk,DocumentSection):
        assert db_session.query(model).count()==0


@pytest.mark.parametrize('privacy',[False,True])
def test_index_inflight_delete_prevents_resurrection(client,db_session,queue_mode,monkeypatch,privacy):
    from app.rag.ingest_worker import ingest_document_version
    from app.db.models import DocumentSection, DocumentCrossRef
    a=actor(db_session); r=upload(db_session,a,dispatch_async=True)
    h=login(client,a); entered=threading.Event(); resume=threading.Event()
    original=service.provider.embed
    def block(texts):
        entered.set(); assert resume.wait(10); return original(texts)
    monkeypatch.setattr(service.provider,'embed',block)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(lambda: asyncio.run(ingest_document_version({},r['task_id'])))
        assert entered.wait(10)
        if privacy:
            response=client.post('/api/v1/privacy/delete-request',json={'confirm':True,'scopes':['personal_documents']},headers=h)
        else:
            response=client.delete(f"/api/v1/personal-documents/{r['document']['id']}",headers=h)
        resume.set(); future.result(timeout=10)
    assert response.status_code==200,response.text
    db_session.expire_all()
    assert db_session.get(IngestionTask,r['task_id']).status=='canceled'
    for model in (DocumentCrossRef,DocumentChunk,DocumentSection): assert db_session.query(model).count()==0


def test_reference_resolution_respects_personal_owner_and_campus_school(db_session):
    from app.db.models import DocumentCrossRef
    a=actor(db_session); b=actor(db_session,'m2a-bob'); root=actor(db_session,'m2a-root','admin')
    own=upload(db_session,a,b'Own referenced policy',title='本人的课程规章')
    upload(db_session,b,b'Foreign referenced policy',title='别人的课程规章')
    source=upload(db_session,a,'依照《本人的课程规章》第三条及《别人的课程规章》第四条。'.encode())
    refs=db_session.scalars(select(DocumentCrossRef).where(DocumentCrossRef.from_version_id==source['version']['id']).order_by(DocumentCrossRef.id)).all()
    assert [(x.target_doc_title,x.resolved_doc_id) for x in refs]==[('本人的课程规章',own['document']['id']),('别人的课程规章',None)]
    campus=upload(db_session,root,b'Campus same school',title='同校校园规章',scope='campus')
    other=upload(db_session,root,b'Campus foreign school',title='跨校校园规章',scope='campus')
    doc=db_session.get(Document,other['document']['id']); doc.school_id=None; db_session.commit()
    source=upload(db_session,root,'依照《同校校园规章》第五条及《跨校校园规章》第六条。'.encode(),scope='campus')
    refs=db_session.scalars(select(DocumentCrossRef).where(DocumentCrossRef.from_version_id==source['version']['id']).order_by(DocumentCrossRef.id)).all()
    assert [(x.target_doc_title,x.resolved_doc_id) for x in refs]==[('同校校园规章',campus['document']['id']),('跨校校园规章',None)]


def test_async_malicious_upload_is_rejected_before_files_or_tasks(client,db_session,queue_mode,b01_files_dir):
    a=actor(db_session); h=login(client,a)
    before=list(b01_files_dir.rglob('*'))
    r=client.post('/api/v1/personal-documents',files={'file':('fake.txt',b'<html><script>evil()</script></html>')},headers=h)
    assert r.status_code==400,r.text
    assert db_session.query(IngestionTask).count()==0 and db_session.query(Document).count()==0
    assert list(b01_files_dir.rglob('*'))==before


def test_manual_retry_authorization_dead_letter_listing_and_idempotency(client,db_session,queue_mode):
    a=actor(db_session); root=actor(db_session,'m2a-root','admin')
    own=upload(db_session,a,dispatch_async=True)
    campus=upload(db_session,root,b'Campus manual retry state',scope='campus',dispatch_async=True)
    t=db_session.get(IngestionTask,campus['task_id']); t.status='dead_letter'; t.attempt=3
    v=db_session.get(DocumentVersion,t.version_id); v.status='failed'; db_session.commit()
    h=login(client,root)
    listed=client.get('/api/v1/admin/tasks?status=dead_letter',headers=h).json()['items']
    assert len(listed)==1 and listed[0]['can_retry'] and listed[0]['is_dead_letter']
    detail=client.get(f"/api/v1/admin/tasks/{t.id}",headers=h).json()
    assert detail['can_retry'] and detail['is_dead_letter']
    personal=client.post(f"/api/v1/admin/tasks/{own['task_id']}/retry",headers=h)
    missing=client.post('/api/v1/admin/tasks/999999/retry',headers=h)
    assert personal.status_code==missing.status_code==404
    assert {k:v for k,v in personal.json().items() if k!='request_id'}=={k:v for k,v in missing.json().items() if k!='request_id'}
    hh={**h,'X-Idempotency-Key':'m2a-retry'}
    r=client.post(f'/api/v1/admin/tasks/{t.id}/retry',headers=hh)
    assert r.status_code==202,r.text
    again=client.post(f'/api/v1/admin/tasks/{t.id}/retry',headers=hh)
    assert again.status_code==202 and again.json()==r.json()
    assert client.post(f'/api/v1/admin/tasks/{t.id}/retry',headers=h).status_code==409
    assert client.post(f'/api/v1/admin/tasks/{t.id}/retry',headers=login(client,a)).status_code==409


def test_mixed_pdf_build_fails_until_every_page_is_readable(db_session,tmp_path):
    from backend.tests.test_m2a_parsing import pdf
    a=actor(db_session)
    path=pdf(tmp_path/'mixed-service.pdf',[([(60,250,'Textual page must remain searchable.')],False),([],False)])
    with pytest.raises(AppError) as failed:
        upload(db_session,a,path.read_bytes(),filename='mixed.pdf')
    assert failed.value.code == 'OCR_REQUIRED'
    db_session.expire_all()
    version = db_session.scalar(select(DocumentVersion))
    assert version.status == 'failed' and version.needs_ocr
    assert db_session.query(DocumentChunk).count() == 0
    assert service.list_library(a, db_session, 'personal') == []
    complete = pdf(tmp_path/'complete.pdf', [([(60,250,'Complete searchable page.')],False)])
    r = upload(db_session,a,complete.read_bytes(),filename='complete.pdf')
    reader=service.get_reader_document(a,db_session,r['document']['id'])
    assert reader['sections'][0]['paragraphs'][0]['section_id']>0
    assert service.format_locator({'type':'table','table_index':2,'page':4})=='第 4 页 · 表格 #3'
