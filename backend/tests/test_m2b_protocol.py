import base64
import json
import time
from concurrent.futures import ThreadPoolExecutor
import pytest
from sqlalchemy import select
from app.core.db import SessionLocal
from app.core.config import settings
from app.core.errors import AppError
from tests.owner_support import Actor
from app.db.models import User, Conversation, UserLlmSetting, Message, MessageCitation, RetrievalTicketUse, RetrievalRecord
from app.conversations import service as S
from app.rag import tickets
from app.rag.answering import result_from_text
from tests.test_m2b_retrieval import corpus


@pytest.fixture
def scene(monkeypatch):
    monkeypatch.setattr(settings,"llm_key_master_secret","v1:"+base64.b64encode(b"m"*32).decode())
    with SessionLocal() as db:
        u=User(username="m2b",password_hash="unused",role="student",school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
        db.add(u);db.flush()
        conv=Conversation(user_id=u.id,scope="campus")
        db.add(conv);db.add(UserLlmSetting(user_id=u.id,mode="local_gateway"));db.commit()
        actor=Actor(u.id,"student",0,"active","m2b","测试","","",3442)
        _,v,c=corpus(db,"不及格须重修或补考")
        return actor,conv.id,v.id


def test_prepare_commit_atomic_replay_and_question(scene):
    actor,cid,vid=scene
    with SessionLocal() as db:
        ready=S.prepare_retrieval(actor,db,cid,"挂科怎么办","m2b-one")
        assert ready["status"]=="ready"
        assert len(ready["retrieval_ticket"].encode())<1024
        assert S.get_conversation(actor,db,cid)["messages"]==[]
        result=S.commit_local_answer(actor,db,cid,ready["retrieval_ticket"],"须重修或补考 [1]")
        assert result["assistant"]["answer_status"]=="answered"
        assert result["user"]["content"]=="挂科怎么办"
        assert db.query(RetrievalTicketUse).count()==1
        assert db.query(RetrievalRecord).count()==1
        with pytest.raises(AppError,match="票据已使用") as exc:
            S.commit_local_answer(actor,db,cid,ready["retrieval_ticket"],"重复 [1]")
        assert exc.value.code=="TICKET_REPLAYED"
        replay=S.prepare_retrieval(actor,db,cid,"挂科怎么办","m2b-one")
        assert replay["replayed"]


def test_synonym_answered_and_view_contracts(scene):
    a,cid,_=scene
    with SessionLocal() as db:
        db.scalar(select(UserLlmSetting)).mode='mock';db.commit()
        corpus(db,'文字复制比不得超过 20%','查重规章')
        for index,query in enumerate(('挂科怎么办','论文查重标准')):
            answer=S.send_message(a,db,cid,query,f'm2b-synonym-{index}')['assistant']
            assert answer['answer_status']=='answered' and '[1]' in answer['content']
            assert set(answer)=={'id','role','content','answer_status','reason_code','created_at','citations','feedback',
                                 'request_id','reason','status','config_summary'}
            assert set(answer['citations'][0])=={'citation_id','citation_no','title','publisher','version_no','locator_text',
                'scope','source_ref','state','reason','published_at','effective_at','accessible','usable'}
            citation=db.get(MessageCitation,answer['citations'][0]['citation_id'])
            assert set(S.citation_view(citation))=={'citation_id','citation_no','title','publisher','version_no','locator_text','scope'}
        unrelated=S.send_message(a,db,cid,'食堂今天有什么菜','m2b-unrelated')['assistant']
        assert unrelated['answer_status']=='refused' and unrelated['reason_code']=='NO_EVIDENCE'


def test_ticket_invalid_expired_cross_scope_missing_key(scene,monkeypatch):
    a,cid,_=scene
    with SessionLocal() as db:
        ready=S.prepare_retrieval(a,db,cid,"挂科怎么办","m2b-two")
        ticket=ready["retrieval_ticket"]
        for altered,actor_id,conv_id,code in [(ticket[:-2]+"xx",a.user_id,cid,"TICKET_INVALID"),
                                              (ticket,a.user_id+1,cid,"TICKET_INVALID"),
                                              (ticket,a.user_id,cid+1,"TICKET_INVALID")]:
            with pytest.raises(AppError) as exc:tickets.verify(altered,actor_id,conv_id)
            assert exc.value.code==code
        with monkeypatch.context() as mp:
            old=tickets.time.time
            mp.setattr(tickets.time,"time",lambda:old()+301)
            with pytest.raises(AppError) as exc:tickets.verify(ticket,a.user_id,cid)
            assert exc.value.code=="TICKET_EXPIRED"
        for scope in ("personal","study"):
            conv=db.get(Conversation,cid);conv.scope=scope;db.commit()
            count=db.query(Message).count()
            for fn,args in [(S.prepare_retrieval,("挂科怎么办","bad-scope")),(S.commit_local_answer,(ticket,"答案 [1]"))]:
                with pytest.raises(AppError) as exc:fn(a,db,cid,*args)
                assert exc.value.status_code==403 and exc.value.code=="SPLIT_PROTOCOL_SCOPE_FORBIDDEN"
            assert db.query(Message).count()==count
        conv.scope="campus";db.commit()
        monkeypatch.setattr(settings,"llm_key_master_secret","")
        with pytest.raises(AppError) as exc:tickets.verify(ticket,a.user_id,cid)
        assert exc.value.status_code==503


def test_commit_invalid_citation_revocation_and_concurrent_replay(scene):
    a,cid,vid=scene
    with SessionLocal() as db:
        r=S.prepare_retrieval(a,db,cid,"挂科怎么办","m2b-three")
        for answer,code in [("无编号","CITATION_MISSING"),("越界 [9]","CITATION_INVALID")]:
            with pytest.raises(AppError) as exc:S.commit_local_answer(a,db,cid,r["retrieval_ticket"],answer)
            assert exc.value.code==code
        def commit(_):
            with SessionLocal() as local:
                try:return S.commit_local_answer(a,local,cid,r["retrieval_ticket"],"重修 [1]")["assistant"]["answer_status"]
                except AppError as exc:return exc.code
        with ThreadPoolExecutor(2) as executor:results=list(executor.map(commit,range(2)))
        assert sorted(results)==["TICKET_REPLAYED","answered"]
        r=S.prepare_retrieval(a,db,cid,"挂科怎么办","m2b-four")
        from app.db.models import DocumentVersion
        db.get(DocumentVersion,vid).status="withdrawn";db.commit()
        response=S.commit_local_answer(a,db,cid,r["retrieval_ticket"],"重修 [1]")
        assert response["assistant"]["reason_code"]=="SOURCE_UNAVAILABLE"
        assert response["assistant"]["citations"]==[]


def test_stream_order_replay_and_metrics(scene):
    a,cid,_=scene
    with SessionLocal() as db:
        db.scalar(select(UserLlmSetting)).mode="mock";db.commit()
        events=list(S.stream_message(a,db,cid,"挂科怎么办","m2b-stream"))
        names=[e.split("\n")[0][7:] for e in events]
        assert names[0]=="stage" and names[-1]=="done" and "sources" in names and "delta" in names
        assert names.index("sources")<names.index("delta")
        assert all(e.endswith("\n\n") for e in events)
        msg=db.scalar(select(Message).where(Message.role=="assistant"))
        assert {"retrieval_ms","rerank_ms","ttft_ms","total_ms","stream"}<=json.loads(msg.latency_json).keys()
        assert len(list(S.stream_message(a,db,cid,"挂科怎么办","m2b-stream")))==1


def test_both_refusal_sentinels():
    for answer in ("<REFUSE_NO_EVIDENCE>","NO_EVIDENCE 即使有编号 [1]"):
        assert result_from_text(answer,[{}])["status"]=="refused"


def test_stream_revoke_and_upstream_error_always_done(scene,monkeypatch):
    a,cid,vid=scene
    from app.db.models import DocumentVersion
    with SessionLocal() as db:
        db.scalar(select(UserLlmSetting)).mode='mock';db.commit()
        def revoke():
            with SessionLocal() as other:
                other.get(DocumentVersion,vid).status='withdrawn';other.commit()
        S.set_generation_hook(revoke)
        try:events=list(S.stream_message(a,db,cid,'挂科怎么办','m2b-stream-revoked'))
        finally:S.set_generation_hook(None)
        assert any(e.startswith('event: revoked\n') for e in events)
        final=json.loads(events[-1].split('data: ',1)[1])
        assert final['assistant']['reason_code']=='SOURCE_UNAVAILABLE'
        assert final['assistant']['citations']==[]
        db.get(DocumentVersion,vid).status='published';db.commit()
        def fail(*args):raise AppError('GENERATION_ERROR','private diagnostics',502)
        monkeypatch.setattr(S.MockLLMProvider,'generate_stream',fail)
        events=list(S.stream_message(a,db,cid,'挂科怎么办','m2b-stream-error'))
        assert any(e.startswith('event: error\n') for e in events)
        assert events[-1].startswith('event: done\n') and 'private diagnostics' not in ''.join(events)
