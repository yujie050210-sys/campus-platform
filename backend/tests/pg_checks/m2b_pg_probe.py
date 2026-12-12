"""M2-B real Docker PG/ARQ/Caddy HTTPS probe. Synthetic m2b database only."""
from __future__ import annotations
import argparse,base64,json,os,sys,time,ssl,hashlib,threading
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import urllib.request,urllib.error

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'backend'))


def main(args):
    ev=Path(args.evidence)
    env=dict(line.split('=',1) for line in (ev/'compose.env').read_text().splitlines() if '=' in line)
    os.environ.update(DATABASE_URL='postgresql+psycopg://campus:m2b-synthetic-only@127.0.0.1:55433/m2b',
        DEMO_MODE='false',MODEL_PROVIDER='mock',FILE_STORAGE_ROOT=str(ev/'host-files'),
        LLM_KEY_MASTER_SECRET=env['LLM_KEY_MASTER_SECRET'],REDIS_URL='redis://127.0.0.1:56380/0')
    import sqlalchemy as sa
    from app.core.db import engine,SessionLocal
    from app.core.config import settings
    from app.core.crypto import encrypt_secret
    from app.auth.service import Actor,create_session,hash_password
    from app.db.models import User,Document,DocumentVersion,DocumentChunk,DocumentSection,DocumentCrossRef,Message,UserLlmSetting,RetrievalTicketUse,RetrievalRecord,StudyTask
    from app.rag.embedding import provider,format_pgvector
    from app.rag.tokenizer import tokenize_for_fts
    from app.rag import retrieval,tickets
    from app.knowledge import service as K
    assert engine.url.database=='m2b'
    result={}
    base='https://localhost:8443/api/v1'
    ssl_context=ssl._create_unverified_context()
    def call(path,body=None,token=None,raw=None,headers=None):
        request=urllib.request.Request(base+path,data=raw if raw is not None else (json.dumps(body).encode() if body is not None else None),
            headers={'Authorization':'Bearer '+(token or student_token),'Origin':'https://localhost:8443',
                     'Content-Type':'application/json',**(headers or {})})
        try:
            with urllib.request.urlopen(request,context=ssl_context,timeout=30) as response:
                return response.status,json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code,json.loads(exc.read())
    def user(db,name,role):
        row=User(username=name,password_hash=hash_password('M2B-Synthetic-2026!'),role=role,school_id=3442)
        db.add(row);db.flush();token,_=create_session(db,row)
        return row.id,token,Actor(row.id,role,0,'active',name,name,'','',3442)
    def doc(db,title,body,scope='campus',school=3442,status='published',owner=None,n=1,parent=None):
        d=Document(title=title,scope=scope,school_id=school,owner_id=owner)
        db.add(d);db.flush()
        v=DocumentVersion(document_id=d.id,version_no=1,status=status,build_state='succeeded',chunk_count=n,embedding_dimension=256)
        db.add(v);db.flush()
        section=None
        if parent:
            section=DocumentSection(version_id=v.id,section_index=0,content=parent,char_count=len(parent))
            db.add(section);db.flush()
        chunks=[]
        for i in range(n):
            content=body if n==1 else f'{body} 第{i}项。'
            vector=provider.embed([content])[0]
            c=DocumentChunk(version_id=v.id,chunk_index=i,content=content,heading_path='第二条',
                embedding_json=json.dumps(vector),section_id=section.id if section else None,span_start=0,span_end=len(body))
            db.add(c);db.flush()
            db.execute(sa.text("UPDATE document_chunk SET embedding_vec=CAST(:vec AS vector),search_tsv=to_tsvector('simple',:tokens) WHERE id=:id"),
                {'vec':format_pgvector(vector),'tokens':tokenize_for_fts(content),'id':c.id})
            chunks.append(c.id)
        db.commit()
        return d.id,v.id,chunks
    with SessionLocal() as db:
        db.execute(sa.text('TRUNCATE TABLE "user", document RESTART IDENTITY CASCADE'))
        db.commit()
        # The g1 historical fixture used explicit ids; advance only this synthetic database's sequences.
        for table in ('document','document_version','document_chunk'):
            db.execute(sa.text(f"SELECT setval(pg_get_serial_sequence('{table}','id'),GREATEST(COALESCE((SELECT max(id) FROM {table}),0),1))"))
        db.commit()
        uid,student_token,actor=user(db,'m2b-probe','student')
        admin_id,admin_token,admin=user(db,'m2b-root','admin')
        other_id,other_token,other=user(db,'m2b-other','student')
        db.add(UserLlmSetting(user_id=other_id,mode='local_gateway'));db.commit()
        d,vid,ids=doc(db,'M2B核心规章','不及格须重修或补考。绩点按平均学分绩点计算。文字复制比不得超过 20%。登记必须按时完成。',n=500)
        db.execute(sa.text('ANALYZE document_chunk'));db.commit()
        plans={}
        # SET LOCAL and EXPLAIN share this exact Connection transaction.
        for label,sql,params in [
            ('dense','SELECT id FROM document_chunk ORDER BY embedding_vec <=> CAST(:v AS vector) LIMIT 30',{'v':format_pgvector(provider.embed(['重修'])[0])}),
            ('sparse',"SELECT id FROM document_chunk WHERE search_tsv @@ to_tsquery('simple',:q) ORDER BY ts_rank_cd(search_tsv,to_tsquery('simple',:q)) DESC LIMIT 30",{'q':'重修'})]:
            with engine.connect() as conn:
                with conn.begin():
                    conn.execute(sa.text('SET LOCAL enable_seqscan = off'))
                    plan=conn.execute(sa.text('EXPLAIN (ANALYZE, FORMAT JSON) '+sql),params).scalar_one()
                    plans[label]=plan
            expected='ix_chunk_vec_hnsw' if label=='dense' else 'ix_chunk_search_tsv'
            assert expected in json.dumps(plan),plan
        (ev/'g2-explain.json').write_text(json.dumps(plans,ensure_ascii=False,indent=2),encoding='utf-8')
        for query in ('重修','补考','绩点','查重'):
            hits=retrieval.retrieve(db,query,[vid]);assert hits,query
        result['g2']={'chunks':500,'indexes':['ix_chunk_vec_hnsw','ix_chunk_search_tsv'],'core_terms':4,'forced_plan_only':True}
    # Upload through HTTPS, and wait for the real standalone ARQ worker.
    boundary='M2BUploadBoundary'
    body='ARQ真实双写。补考与重修办理要求。'.encode()
    upload=(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="m2b-arq.txt"\r\nContent-Type: text/plain\r\n\r\n'.encode()+body+f'\r\n--{boundary}--\r\n'.encode())
    code,response=call('/personal-documents',raw=upload,headers={'Content-Type':f'multipart/form-data; boundary={boundary}'})
    assert code==202,response
    upload_vid=response['version']['id']
    for _ in range(80):
        code,state=call('/personal-documents/tasks/'+str(response['task_id']))
        if state['status']=='succeeded':break
        assert state['status'] not in ('failed','dead_letter'),state
        time.sleep(.25)
    else:raise AssertionError(state)
    with SessionLocal() as db:
        counts=db.execute(sa.text('SELECT count(*),count(embedding_vec),count(search_tsv) FROM document_chunk WHERE version_id=:v'),{'v':upload_vid}).one()
        assert counts[0]>0 and len(set(counts))==1,counts
        assert db.get(DocumentVersion,upload_vid).embedding_model=='mock-hash-bigram-v1'
        result['g2']['arq_dual_write']=list(counts)
        # g3: usable set is obtained from the actual ownership/school resolver.
        da,va,ca=doc(db,'规章A','重修按《规章B》第二条办理。')
        dbb,vb,cb=doc(db,'规章B','第二条 特殊学生可以免除登记手续。')
        forbidden=[]
        other_school=db.scalar(sa.text('SELECT min(id) FROM school WHERE id<>3442'))
        for title,scope,school,status,owner in [('跨校C','campus',other_school,'published',None),('未发布C','campus',3442,'draft',None),('个人C','personal',None,'ready',other_id)]:
            dc,vc,cc=doc(db,title,'第二条 私密材料不可泄漏。',scope,school,status,owner)
            forbidden+=cc
            db.add(DocumentCrossRef(from_version_id=va,from_chunk_id=ca[0],resolved_doc_id=dc,target_doc_title=title,target_article='第二条'))
        db.add(DocumentCrossRef(from_version_id=va,from_chunk_id=ca[0],resolved_doc_id=dbb,target_doc_title='规章B',target_article='第二条'))
        db.commit()
        # Isolate the A/B retrieval case from the independent 500-row load fixture.
        usable=K.resolve_access(actor,db,'campus')['usable_version_ids']
        ab=[x for x in usable if x in (va,vb) or any(x==db.get(DocumentChunk,c).version_id for c in forbidden)]
        orders=[[i['chunk_id'] for i in retrieval.retrieve(db,'重修按规章B办理',ab)] for _ in range(5)]
        assert all(o==orders[0] for o in orders) and cb[0] in orders[0] and not set(orders[0])&set(forbidden),orders
        result['g3']={'orders':orders,'forbidden_leaks':0}
        # Restore-based backup checks an actual task row, independent of uploaded files.
        task=StudyTask(owner_id=uid,title='M2B恢复探针',scheduled_date=__import__('datetime').date.today())
        db.add(task);db.commit()
        backup={'task_id':task.id,'file_path':response['version']['file_path'] if 'file_path' in response['version'] else None}
        upload_version=db.get(DocumentVersion,upload_vid)
        backup.update(file_path=upload_version.file_path,file_sha256=hashlib.sha256(body).hexdigest())
        (ev/'backup-probe.json').write_text(json.dumps(backup,ensure_ascii=False),encoding='utf-8')
    def conversation(scope='campus',token=None):
        code,r=call('/conversations',{'scope':scope},token)
        assert code==200,r
        return r['id']
    def stream(cid,request_id,query='重修补考',on_first=None):
        req=urllib.request.Request(base+f'/conversations/{cid}/messages/stream',data=json.dumps({'content':query,'client_request_id':request_id}).encode(),
            headers={'Authorization':'Bearer '+student_token,'Origin':'https://localhost:8443','Content-Type':'application/json','Accept':'text/event-stream'})
        tick=time.perf_counter();events=[];name=None;data=[];first=False
        with urllib.request.urlopen(req,context=ssl_context,timeout=30) as r:
            assert 'text/event-stream' in r.headers['Content-Type']
            for raw in r:
                line=raw.decode().rstrip('\r\n')
                if line.startswith('event:'):name=line[6:].strip()
                elif line.startswith('data:'):data.append(line[5:].lstrip())
                elif not line and data:
                    events.append({'event':name,'t':round(time.perf_counter()-tick,4),'data':json.loads('\n'.join(data))});data=[]
                    if name=='delta' and not first:
                        first=True
                        if on_first:on_first()
        assert events[-1]['event']=='done',events
        return events
    cid=conversation()
    fast=stream(cid,'m2b-fast-stream')
    assert fast[-1]['data']['assistant']['answer_status']=='answered',fast
    assert fast[-1]['data']['ttft_ms']<300,fast
    replay=stream(cid,'m2b-fast-stream');assert len(replay)==1 and replay[0]['data']['replayed']
    with SessionLocal() as db:
        config=UserLlmSetting(user_id=uid,mode='byok',base_url='http://127.0.0.1:18765/v1',model_name='m2b-slow-stub')
        config.api_key_ciphertext,config.api_key_nonce,config.key_version=encrypt_secret('synthetic-stub-key')
        db.add(config);db.commit()
    slow=stream(cid,'m2b-slow-stream','登记必须按时完成')
    first=next(x['t'] for x in slow if x['event']=='delta');done=slow[-1]['t']
    assert first<1.2 and done>=2 and first<.5*done,(first,done)
    assert slow[-1]['data']['assistant']['answer_status']=='answered',slow[-1]
    def revoke():
        with SessionLocal() as db:
            db.execute(sa.update(DocumentVersion).where(DocumentVersion.id.in_([vid,va,vb])).values(status='withdrawn'));db.commit()
    revoked=stream(cid,'m2b-revoke-stream','登记必须按时完成',on_first=revoke)
    assert 'revoked' in [x['event'] for x in revoked]
    assert revoked[-1]['data']['assistant']['reason_code']=='SOURCE_UNAVAILABLE' and revoked[-1]['data']['assistant']['citations']==[]
    with SessionLocal() as db:
        for v in (vid,va,vb):db.get(DocumentVersion,v).status='published'
        db.scalar(sa.select(UserLlmSetting).where(UserLlmSetting.user_id==uid)).mode='local_gateway';db.commit()
        msg=db.scalar(sa.select(Message).where(Message.request_id=='m2b-fast-stream',Message.role=='assistant'))
        metrics=json.loads(msg.latency_json)
        assert {'retrieval_ms','rerank_ms','ttft_ms','total_ms','stream'}<=metrics.keys()
    result['g7']={'fast':fast,'slow':slow,'replay':replay,'revoked':revoked,'metrics':metrics}
    split=conversation()
    def prepare(req='m2b-prepare',target=split,token=None):
        code,r=call(f'/conversations/{target}/prepare-retrieval',{'content':'挂科怎么办','client_request_id':req},token)
        assert code==200 and r['status']=='ready',(code,r)
        return r['retrieval_ticket']
    def commit(ticket,answer='须重修或补考 [1]',target=split,token=None):
        return call(f'/conversations/{target}/commit-local-answer',{'retrieval_ticket':ticket,'answer_text':answer},token)
    ticket=prepare()
    for answer,expected in [('无引用','CITATION_MISSING'),('越界 [9]','CITATION_INVALID')]:
        code,r=commit(ticket,answer);assert r['code']==expected,(code,r)
    negative=[]
    code,r=commit(ticket[:-2]+'xx');assert (code,r['code'])==(403,'TICKET_INVALID');negative.append(r['code'])
    code,r=commit(ticket,target=conversation());assert (code,r['code'])==(403,'TICKET_INVALID');negative.append('cross-conversation')
    code,r=commit(ticket,target=conversation(token=other_token),token=other_token);assert (code,r['code'])==(403,'TICKET_INVALID');negative.append('cross-user')
    # Mint expired capability using the actual signer, with an old issue clock (no product patch).
    import hmac
    decoded=tickets.verify(ticket,uid,split);decoded.update(iat=int(time.time())-301,exp=int(time.time())-1)
    body64=tickets._b64(json.dumps(decoded,separators=(',',':')).encode())
    expired=body64+'.'+tickets._b64(hmac.new(tickets._key(),body64.encode(),hashlib.sha256).digest())
    code,r=commit(expired);assert (code,r['code'])==(403,'TICKET_EXPIRED');negative.append(r['code'])
    with ThreadPoolExecutor(2) as pool:concurrent=list(pool.map(lambda _:commit(ticket),range(2)))
    assert sorted(x[0] for x in concurrent)==[200,409],concurrent
    assert next(r for c,r in concurrent if c==409)['code']=='TICKET_REPLAYED'
    code,r=commit(ticket);assert (code,r['code'])==(409,'TICKET_REPLAYED');negative.append(r['code'])
    good=next(r for c,r in concurrent if c==200)
    assert good['assistant']['answer_status']=='answered' and good['assistant']['citations']
    for scope in ('personal','study'):
        forbidden_cid=conversation(scope)
        with SessionLocal() as db:before=db.scalar(sa.select(sa.func.count()).select_from(Message))
        for path,payload in [('prepare-retrieval',{'content':'挂科怎么办','client_request_id':'m2b-no-exfil'}),('commit-local-answer',{'retrieval_ticket':ticket,'answer_text':'答案 [1]'})]:
            code,r=call(f'/conversations/{forbidden_cid}/{path}',payload)
            assert (code,r['code'])==(403,'SPLIT_PROTOCOL_SCOPE_FORBIDDEN'),r
        with SessionLocal() as db:assert db.scalar(sa.select(sa.func.count()).select_from(Message))==before
    revoked_ticket=prepare('m2b-prepare-revoked')
    revoke()
    code,r=commit(revoked_ticket);assert code==200 and r['assistant']['reason_code']=='SOURCE_UNAVAILABLE' and r['assistant']['citations']==[],r
    with SessionLocal() as db:
        consumed=db.scalar(sa.select(sa.func.count()).select_from(RetrievalTicketUse))
        records=db.scalar(sa.select(sa.func.count()).select_from(RetrievalRecord))
        assert consumed==2 and records>0
        db.scalar(sa.select(UserLlmSetting).where(UserLlmSetting.user_id==uid)).mode='mock';db.commit()
    for path,payload in [('prepare-retrieval',{'content':'挂科怎么办','client_request_id':'m2b-disabled'}),('commit-local-answer',{'retrieval_ticket':ticket,'answer_text':'答案 [1]'})]:
        code,r=call(f'/conversations/{split}/{path}',payload);assert (code,r['code'])==(409,'LOCAL_GATEWAY_NOT_ENABLED')
    # Missing master key is exercised against the production verifier in a fresh subprocess by g8-key command.
    result['g8']={'answered':good,'negative':negative,'concurrent_statuses':[x[0] for x in concurrent],
                   'revoked':r if False else 'SOURCE_UNAVAILABLE','ticket_use_count':consumed,'retrieval_records':records}
    (ev/'pg-probe-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:('PASS' if k!='g2' else v) for k,v in result.items()},ensure_ascii=False))
    engine.dispose()


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--evidence',required=True)
    main(parser.parse_args())
