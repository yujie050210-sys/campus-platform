"""P1 real owner-session correction and cancellation acceptance."""
import hashlib
import json
import uuid

from sqlalchemy import select, func

from app.core.db import SessionLocal
from app.db.models import (User, School, Conversation, Message, Feedback, EvalCandidate, DocumentVersion,
    AgentRun, AgentAction, StudyPlan, StudyTask, TaskEvent, MutationRecord, AuditLog)

API='/api/v1'


def _ok(response):
    assert response.status_code==200,response.text
    return response.json()


def _campus(client):
    with SessionLocal() as db:
        s=db.get(School,3442); s.has_campus_kb=True; db.commit()
    _ok(client.patch(API+'/settings/profile',json={'department':'计算机学院','grade':'2026级'}))
    return _ok(client.post(API+'/conversations',json={'scope':'campus','title':'可修改的标题'}))['id']


def _ask(client,cid,question='第二课堂学分如何认定',key=None):
    return _ok(client.post(f'{API}/conversations/{cid}/messages',json={'content':question,'client_request_id':key or str(uuid.uuid4())}))


def _upload(client,number=30,document_id=None,grades=None):
    path=f'/admin/documents/{document_id}/versions' if document_id else '/admin/documents'
    return _ok(client.post(API+path,data={'title':'合成第二课堂学分规定','category':'教务','publisher':'合成教务处',
        'published_at':'2026-01-01','effective_at':'2026-01-01','expires_at':'2099-12-31',
        'departments':json.dumps(['计算机学院']),'grades':json.dumps(grades or ['2026级'])},
        files={'file':('rule.txt',f'第二课堂学分认定办法：学生第二课堂必须修满{number}学分，由学院材料审核后认定，学生应提交活动证明材料。'.encode(),'text/plain')}))


def _publish(client,upload,replaces=()):
    v=upload['version']
    return _ok(client.post(f"{API}/admin/versions/{v['id']}/publish",json={'replaces_version_ids':list(replaces),'expected_version':v['version_no']}))


def test_feedback_to_candidate_review_export_and_resolve(client,owner_headers):
    cid=_campus(client)
    _ask(client,cid,'第一问如何办理')
    answer=_ask(client,cid,'第二问如何申请电话13812345678')['assistant']
    mid=answer['id']; assert cid!=mid
    payload={'rating':'down','issue_type':'incorrect','comment':'合成纠错'}
    first=_ok(client.post(f'{API}/messages/{mid}/feedback',json=payload))['feedback']
    assert _ok(client.post(f'{API}/messages/{mid}/feedback',json=payload))['feedback']['id']==first['id']
    assert client.post(f'{API}/messages/{mid}/feedback',json={'rating':'up'}).status_code==409
    listed=_ok(client.get(API+'/admin/feedback'))['items'][0]
    assert listed['conversation_id']==cid and listed['question']=='第二问如何申请电话13812345678' and listed['eval_candidate_id'] is None
    _ok(client.patch(f"{API}/admin/feedback/{first['id']}",json={'status':'processing'}))
    assert client.post(API+'/admin/eval-candidates',json={'feedback_id':first['id'],'message_id':mid-1}).status_code==404
    item=_ok(client.post(API+'/admin/eval-candidates',json={'feedback_id':first['id'],'message_id':mid}))
    assert '13812345678' not in json.dumps(item)
    assert _ok(client.get(API+'/admin/feedback'))['items'][0]['eval_candidate_id']==item['id']
    for status,extra in [('draft',{}),('labelled',{'expected_status':'refused','expected_reason_code':'NO_PUBLISHED_SOURCE'}),('approved',{})]:
        item=_ok(client.patch(f"{API}/admin/eval-candidates/{item['id']}",json={'expected_version':item['version'],'status':status,**extra}))
    export=_ok(client.post(API+'/admin/eval-candidates/export',json={}))
    download=client.get(f"{API}/admin/eval-candidates/exports/{export['batch_id']}/download")
    assert download.status_code==200
    record=json.loads(download.content)
    assert 'bad_answer_redacted' not in record and 'source_message_id' not in record
    resolved=_ok(client.patch(f"{API}/admin/feedback/{first['id']}",json={'status':'resolved','resolution':'已补充材料并审核'}))
    assert resolved['conversation_id']==cid and resolved['eval_candidate_id']==item['id']
    # Source aliases, rating, role, pending and deleted boundaries use the same 404.
    up=_ask(client,cid,'另一问题')['assistant']['id']
    uf=_ok(client.post(f'{API}/messages/{up}/feedback',json={'rating':'up'}))['feedback']['id']
    assert client.post(API+'/admin/eval-candidates',json={'feedback_id':uf,'message_id':up}).status_code==404
    with SessionLocal() as db:
        usermsg=db.scalar(select(Message).where(Message.conversation_id==cid,Message.role=='user'))
        uid=usermsg.id
        pending=Message(conversation_id=cid,role='assistant',content='',answer_status='rag_pending'); db.add(pending); db.commit(); pending_id=pending.id
    assert client.post(f'{API}/messages/{uid}/feedback',json={'rating':'down'}).status_code==404
    assert client.post(f'{API}/messages/{pending_id}/feedback',json={'rating':'down'}).status_code==404
    # Pair interleaved requests by request ID, never by the renamed conversation title.
    with SessionLocal() as db:
        db.add_all([Message(conversation_id=cid,role='user',request_id='pair-a',content='并发原问题甲'),
                    Message(conversation_id=cid,role='user',request_id='pair-b',content='并发原问题乙')]); db.flush()
        paired=Message(conversation_id=cid,role='assistant',request_id='pair-a',content='合成拒答',answer_status='refused')
        missing=Message(conversation_id=cid,role='assistant',request_id='missing',content='合成拒答',answer_status='refused')
        db.add_all([paired,missing]); db.commit(); paired_id,missing_id=paired.id,missing.id
    paired_fid=_ok(client.post(f'{API}/messages/{paired_id}/feedback',json={'rating':'down'}))['feedback']['id']
    paired_candidate=_ok(client.post(API+'/admin/eval-candidates',json={'feedback_id':paired_fid,'message_id':paired_id}))
    assert paired_candidate['question_redacted']=='并发原问题甲'
    missing_fid=_ok(client.post(f'{API}/messages/{missing_id}/feedback',json={'rating':'down'}))['feedback']['id']
    assert client.post(API+'/admin/eval-candidates',json={'feedback_id':missing_fid,'message_id':missing_id}).status_code==404
    listed={item['id']:item for item in _ok(client.get(API+'/admin/feedback'))['items']}
    assert listed[paired_fid]['question']=='并发原问题甲' and listed[missing_fid]['question']==''
    _ok(client.delete(f'{API}/conversations/{cid}'))
    assert client.post(f'{API}/messages/{mid}/feedback',json=payload).status_code==404


def test_correction_publish_reask_compares_two_results(client,owner_headers):
    cid=_campus(client); request=str(uuid.uuid4())
    original=_ask(client,cid,key=request)['assistant']
    assert original['status']=='refused' and original['reason_code']=='NO_PUBLISHED_SOURCE'
    upload=_upload(client)
    assert _ask(client,cid)['assistant']['status']=='refused'
    _publish(client,upload)
    replay=_ask(client,cid,key=request)
    assert replay['replayed'] and replay['assistant']['id']==original['id']
    after=_ask(client,cid)['assistant']
    assert after['status']=='answered' and after['reason_code']=='OK' and '30' in after['content']
    assert after['citations'] and after['citations'][0]['version_no']==upload['version']['version_no']
    source=_ok(client.get(f"{API}/sources/{after['citations'][0]['citation_id']}"))
    assert '30' in json.dumps(source,ensure_ascii=False)
    messages=_ok(client.get(f'{API}/conversations/{cid}/messages'))['items']
    assert next(m for m in messages if m['id']==original['id'])['status']=='refused'


def test_replace_version_masks_history_and_candidate_before_reask(client,owner_headers):
    cid=_campus(client); v1=_upload(client); _publish(client,v1)
    old=_ask(client,cid)['assistant']; assert '30' in old['content']
    fid=_ok(client.post(f"{API}/messages/{old['id']}/feedback",json={'rating':'down'}))['feedback']['id']
    candidate=_ok(client.post(API+'/admin/eval-candidates',json={'feedback_id':fid,'message_id':old['id']}))
    assert '30' in candidate['bad_answer_redacted']
    v2=_upload(client,32,v1['document']['id'])
    assert '30' in _ask(client,cid)['assistant']['content']
    v3=_upload(client,24,v1['document']['id'],['2025级']); _publish(client,v3)
    result=_publish(client,v2,[v1['version']['id']]); assert result['replaced_ids']==[v1['version']['id']]
    new=_ask(client,cid)['assistant']; assert new['status']=='answered' and '32' in new['content']
    history=_ok(client.get(f'{API}/conversations/{cid}/messages'))['items']
    masked=next(m for m in history if m['id']==old['id'])
    assert masked['status']=='answered' and masked['content']==''
    assert masked['citations'][0]['version_no']==1 and masked['citations'][0]['locator_text']==''
    assert not masked['citations'][0]['usable']
    detail=_ok(client.get(f'{API}/admin/messages/{cid}'))['messages']
    assert next(m for m in detail if m['id']==old['id'])['content']==''
    exported=_ok(client.get(API+'/privacy/export'))['messages']
    exported_answers=[m for m in exported if m['conversation_id']==cid and m['role']=='assistant']
    assert exported_answers[0]['content']==''
    source=_ok(client.get(f"{API}/sources/{new['citations'][0]['citation_id']}"))
    assert source['version_no']==2 and '32' in json.dumps(source,ensure_ascii=False)
    assert _ok(client.get(API+'/admin/feedback'))['items'][0]['answer_preview']==''
    listed=_ok(client.get(API+'/admin/eval-candidates'))['items'][0]; assert listed['bad_answer_redacted']==''
    repeated=_ok(client.post(API+'/admin/eval-candidates',json={'feedback_id':fid,'message_id':old['id']})); assert repeated['bad_answer_redacted']==''
    patched=_ok(client.patch(f"{API}/admin/eval-candidates/{candidate['id']}",json={'expected_version':repeated['version'],'status':'draft'})); assert patched['bad_answer_redacted']==''
    with SessionLocal() as db:
        assert db.get(DocumentVersion,v3['version']['id']).status=='published'
        c=db.get(EvalCandidate,candidate['id']); c.source_message_id=None; db.commit()
    assert _ok(client.get(API+'/admin/eval-candidates'))['items'][0]['bad_answer_redacted']==''


def _study_snapshot():
    with SessionLocal() as db:
        return {m.__tablename__:db.scalar(select(func.count()).select_from(m)) for m in (AgentRun,AgentAction,StudyPlan,StudyTask,TaskEvent)} | {
            'confirmed':db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action=='agent.confirmed')),
            'receipts':db.scalar(select(func.count()).select_from(MutationRecord).where(MutationRecord.action=='agent.confirm'))}


def test_plan_run_cancel_twice_then_confirm_has_zero_study_writes(client,owner_headers):
    before=_study_snapshot()
    run=_ok(client.post(API+'/agent/runs',json={'message':'帮我制定数据结构复习计划，每天90分钟'}))
    action=run['action']; pending=_study_snapshot()
    assert pending['agent_run']==before['agent_run']+1 and pending['agent_action']==before['agent_action']+1
    for _ in range(2):
        result=_ok(client.post(f"{API}/agent/actions/{action['id']}/cancel"))
        assert result['action']['status']=='cancelled'
    response=client.post(f"{API}/agent/actions/{action['id']}/confirm",json={'preview_hash':action['preview_hash']},headers={'X-Idempotency-Key':str(uuid.uuid4())})
    assert response.status_code==409 and response.json()['code']=='ACTION_CANCELLED'
    after=_study_snapshot()
    assert after==pending
    for key in ('study_plan','study_task','task_event','confirmed','receipts'): assert after[key]==before[key]
    with SessionLocal() as db:
        row=db.get(AgentAction,action['id']); assert row.status=='cancelled' and json.loads(row.result_json)=={}
        assert row.confirmed_at is None
    assert _ok(client.get(API+'/agent/actions'))['items'][0]['status']=='cancelled'
