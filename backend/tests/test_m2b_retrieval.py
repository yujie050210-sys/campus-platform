import json
import pytest
from sqlalchemy import select
from app.core.db import SessionLocal
from app.db.models import Document, DocumentVersion, DocumentChunk, DocumentSection, DocumentCrossRef
from app.rag.embedding import provider
from app.rag import retrieval


def corpus(db, text, title="规章", section=None):
    doc = Document(title=title, scope="campus", school_id=3442)
    db.add(doc); db.flush()
    version = DocumentVersion(document_id=doc.id, version_no=1, status="published", build_state="ready")
    db.add(version); db.flush()
    parent = None
    if section:
        parent = DocumentSection(version_id=version.id, section_index=0, content=section, char_count=len(section))
        db.add(parent); db.flush()
    chunk = DocumentChunk(version_id=version.id, chunk_index=0, content=text, heading_path="第二条",
                          section_id=parent.id if parent else None, span_start=0, span_end=len(text),
                          embedding_json=json.dumps(provider.embed([text])[0]))
    db.add(chunk); db.commit()
    return doc, version, chunk


def test_bigram_ascii_and_expansion():
    from app.rag.tokenizer import tokenize_for_fts, expand_synonyms, SYNONYM_GROUPS
    assert tokenize_for_fts("不及格重修 GPA 2024 中") == "不及 及格 格重 重修 gpa 2024 中"
    assert len(SYNONYM_GROUPS) >= 12
    assert "复制" in tokenize_for_fts(expand_synonyms("查重"))


@pytest.mark.parametrize("body,query", [("不及格须重修或补考", "挂科怎么办"),
                                         ("文字复制比不得超过 20%", "论文查重标准")])
def test_synonym_gate_and_unrelated_refusal(body, query):
    with SessionLocal() as db:
        _, v, _ = corpus(db, body)
        assert retrieval.retrieve(db, query, [v.id])
        assert retrieval.retrieve(db, "食堂今天有什么菜", [v.id]) == []


def test_xref_allowed_current_only_deterministic_and_parent():
    with SessionLocal() as db:
        a, va, ca = corpus(db, "重修按《规章B》第二条办理", "规章A")
        b, vb, cb = corpus(db, "第二条 特殊学生可以免除手续", "规章B")
        c, vc, cc = corpus(db, "第二条 私密不可外带", "规章C")
        for target in (b, c):
            db.add(DocumentCrossRef(from_version_id=va.id, from_chunk_id=ca.id, resolved_doc_id=target.id,
                                    target_doc_title=target.title, target_article="第二条"))
        db.commit()
        orders = [[x["chunk_id"] for x in retrieval.retrieve(db, "重修怎么办", [va.id, vb.id])] for _ in range(5)]
        assert all(x == orders[0] for x in orders)
        assert cb.id in orders[0] and cc.id not in orders[0]
        body = "学生必须按时注册。"
        parent = body + "但下列情形除外：因病获批者可以延期。"
        _, v, child = corpus(db, body, section=parent)
        hits = retrieval.retrieve(db, "学生注册", [v.id])
        assert hits[0]["text"] == body
        assert "因病获批者可以延期" in hits[0]["llm_context"]
        assert sum(len(x["llm_context"]) for x in hits) <= 3500


def test_parent_duplicate_and_long_window_keep_child_and_citation_views():
    from app.rag.answering import build_prompts
    with SessionLocal() as db:
        text='注册必须完成。'
        parent='前言。'*1100+text+'但下列情形除外：因病可延期。'+'附件。'*1100
        _,version,child=corpus(db,text,section=parent)
        db.add(DocumentChunk(version_id=version.id,chunk_index=1,content='但下列情形除外：注册因病可延期。',
            section_id=child.section_id,span_start=3300,span_end=3330,
            embedding_json=json.dumps(provider.embed(['注册因病可延期'])[0])))
        db.commit()
        hits=retrieval.retrieve(db,'注册完成',[version.id])
        assert len(hits)==1 and len(hits[0]['matched_spans'])==2
        _,prompt=build_prompts('注册完成',hits)
        assert text in prompt and '因病可延期' in prompt
        assert len(prompt.split('资料：\n',1)[1].split('\n\n问题：',1)[0])<=3500
        assert hits[0]['text'] in ('注册必须完成。','但下列情形除外：注册因病可延期。')
