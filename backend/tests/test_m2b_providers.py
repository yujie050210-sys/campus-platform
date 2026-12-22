import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import contextmanager
import pytest
from app.rag.rerank import IdentityReranker, OpenAICompatibleReranker
from app.rag.embedding import OpenAICompatibleEmbeddingProvider
from app.rag.answering import OpenAICompatibleLLMProvider
from app.rag import retrieval
from app.core.db import SessionLocal
from tests.test_m2b_retrieval import corpus


@contextmanager
def stub():
    state={"status":200,"delay":0,"calls":[],"stream":False,"stream_done_at":None}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["calls"].append(body)
            time.sleep(state["delay"])
            self.send_response(state["status"])
            if state["status"]==302:self.send_header("Location","http://127.0.0.1/forbidden")
            self.send_header("Content-Type","text/event-stream" if state["stream"] else "application/json")
            self.end_headers()
            try:
                if state["stream"]:
                    for token in ["必须","登记"," [1]"]:
                        time.sleep(.15)
                        self.wfile.write(('data: '+json.dumps({"choices":[{"delta":{"content":token}}]})+'\n\n').encode());self.wfile.flush()
                    state["stream_done_at"]=time.monotonic()
                    self.wfile.write(b'data: [DONE]\n\n');self.wfile.flush()
                elif self.path.endswith("embeddings"):
                    self.wfile.write(json.dumps({"data":[{"index":i,"embedding":[1.]+[0.]*255} for i in range(len(body["input"]))]}).encode())
                else:
                    self.wfile.write(json.dumps({"results":[{"index":1,"relevance_score":.9},{"index":0,"relevance_score":.2}]}).encode())
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield state,f"http://127.0.0.1:{server.server_port}"
    finally:server.shutdown();server.server_close();thread.join(5)


def test_identity_and_rerank_real_http_security_and_fallback():
    items=[{"chunk_id":1,"text":"甲"},{"chunk_id":2,"text":"乙"}]
    with stub() as (state,url):
        assert IdentityReranker().rerank("问题",items,2)==items and state["calls"]==[]
        with pytest.raises(ValueError):OpenAICompatibleReranker(url)
        for private in ("https://10.0.0.1","https://169.254.169.254","https://192.168.1.2"):
            with pytest.raises(ValueError):OpenAICompatibleReranker(private)
        ranker=OpenAICompatibleReranker(url,allow_loopback=True)
        assert ranker.rerank("问题",items,2)[0]["chunk_id"]==2
        for status in (302,500):
            state["status"]=status
            assert ranker.rerank("问题",items,2)==items and ranker.used_fallback
        state.update(status=200,delay=3.2)
        tick=time.monotonic()
        assert ranker.rerank("问题",items,2)==items and ranker.used_fallback
        assert time.monotonic()-tick<3.15


def test_embedding_http_and_real_sse_parser():
    with stub() as (state,url):
        provider=OpenAICompatibleEmbeddingProvider(url,"synthetic","stub",allow_loopback=True)
        assert len(provider.embed(["中文"])[0])==256
        state["stream"]=True
        llm=OpenAICompatibleLLMProvider(url,"","stub",2)
        stream=llm.generate_stream("system","question")
        first=next(stream);first_at=time.monotonic()
        assert first=="必须"
        assert "".join(stream)=="登记 [1]"
        # 流式：首块须早于服务端写完全部三块到达。用两个时刻的相对先后代替固定 0.14s 阈值，避免慢 runner 抖动。
        assert first_at<state["stream_done_at"]
        assert state["calls"][-1]["stream"] is True


def test_embedding_send_dimensions_is_opt_in(monkeypatch):
    with stub() as (state,url):
        provider=OpenAICompatibleEmbeddingProvider(url,"synthetic","stub",allow_loopback=True)
        monkeypatch.delenv("EMBEDDING_SEND_DIMENSIONS",raising=False)
        assert len(provider.embed(["中文"])[0])==256
        assert "dimensions" not in state["calls"][-1]
        for value in ("1","true","yes","on"):
            monkeypatch.setenv("EMBEDDING_SEND_DIMENSIONS",value)
            assert len(provider.embed(["中文"])[0])==256
            assert state["calls"][-1]["dimensions"]==256
            assert state["calls"][-1]["input"]==["中文"] and state["calls"][-1]["model"]=="stub"
        for value in ("0","false",""):
            monkeypatch.setenv("EMBEDDING_SEND_DIMENSIONS",value)
            assert len(provider.embed(["中文"])[0])==256
            assert "dimensions" not in state["calls"][-1]


def test_rerank_fallback_reaches_persisted_latency(monkeypatch):
    with stub() as (state,url):
        state['status']=500
        ranker=OpenAICompatibleReranker(url,allow_loopback=True)
        monkeypatch.setattr(retrieval,'get_reranker',lambda:ranker)
        with SessionLocal() as db:
            _,v,_=corpus(db,'不及格须重修或补考')
            metrics={}
            hits=retrieval.retrieve(db,'挂科怎么办',[v.id],metrics=metrics)
            assert hits and metrics['rerank_fallback'] is True
            from app.db.models import User,Conversation,Message
            from tests.owner_support import Actor
            from app.conversations import service
            from sqlalchemy import select
            user=User(username='fallback',password_hash='unused',school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
            db.add(user);db.flush()
            conversation=Conversation(user_id=user.id,scope='campus')
            db.add(conversation);db.commit()
            actor=Actor(user.id,'student',0,'active','fallback','测试','','',3442)
            answer=service.send_message(actor,db,conversation.id,'挂科怎么办','m2b-fallback')
            message=db.get(Message,answer['assistant']['id'])
            assert json.loads(message.latency_json)['rerank_fallback'] is True
