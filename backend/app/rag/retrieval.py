"""PostgreSQL/SQLite hybrid retrieval, deterministic RRF and bounded parent context."""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections import Counter

from sqlalchemy import select, text, bindparam
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models import Document, DocumentChunk, DocumentVersion, DocumentSection, DocumentCrossRef
from app.rag.embedding import cosine, provider, get_embedding_provider, format_pgvector
from app.rag.tokenizer import tokenize_for_fts, expand_synonyms, equivalent_text
from app.rag.rerank import get_reranker, OpenAICompatibleReranker, RERANK_SCORE_THRESHOLD

STOP_CHARS = set("的了是在和与有着过吗呢吧啊什么怎么多少请问我你他她它们这那个可以需要及或为就都也很还从对把被让给到")
# 门控阈值在演示语料上标定，属于工程起点，不是通用安全值
COVERAGE_STRONG = 0.45
COVERAGE_MIN = 0.25
SIM_MIN = 0.2
COVERAGE_WITH_SIM = 0.26
SIM_WITH_COVERAGE = 0.22
LONG_PHRASE = 3


class RetrievalEvidence(list):
    def __init__(self, items, metrics):
        super().__init__(items)
        self.metrics = metrics


def content_grams(text: str) -> set[str]:
    """抽取证据门控用的字符二元组，过滤虚词。"""
    normalized = re.sub(r"[^\u4e00-\u9fffa-zA-Z0-9]", "", text.lower())
    grams: set[str] = set()
    for i in range(len(normalized) - 1):
        gram = normalized[i : i + 2]
        if any(ch in STOP_CHARS for ch in gram):
            continue
        grams.add(gram)
    return grams


def _longest_common(a: str, b: str) -> int:
    best = 0
    previous = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        current = [0] * (len(b) + 1)
        left = a[i - 1]
        for j in range(1, len(b) + 1):
            if left == b[j - 1]:
                current[j] = previous[j - 1] + 1
                if current[j] > best:
                    best = current[j]
        previous = current
    return best


def digest(value) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                         allow_nan=False, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def row_digest(row) -> str:
    """Hash actual values, including offsets and metadata, even for a same-ID rebuild."""
    values = {column.name: getattr(row, column.name) for column in row.__table__.columns}
    for key, value in values.items():
        if key.endswith("_json") and isinstance(value, str):
            try:
                values[key] = json.loads(value)
            except ValueError:
                pass
    return digest(values)


def evidence_digest(version_digest, children, parent):
    return digest([version_digest, [row_digest(child) for child in children],
                   row_digest(parent) if parent is not None else None])


def retrieve(
    db: Session,
    query: str,
    version_ids: list[int],
    top_k: int | None = None,
    candidate_k: int | None = None,
    min_similarity: float = 0.0,
    metrics: dict | None = None,
    *, before_rerank=None,
) -> list[dict]:
    metrics = metrics if metrics is not None else {}
    metrics.update(retrieval_executed=bool(version_ids), raw_candidate_count=0,
                   retrieval_count=0, top1_rerank=None, gate_reason="NO_CANDIDATES")
    try:
        return _retrieve(db, query, version_ids, top_k, candidate_k, min_similarity, metrics, before_rerank)
    except Exception as exc:
        exc._rag_metrics = metrics
        raise


def _retrieve(db, query, version_ids, top_k, candidate_k, min_similarity, metrics, before_rerank):
    if not version_ids:
        return RetrievalEvidence([], metrics)
    began = time.perf_counter()
    top_k = top_k or settings.rag_top_k
    candidate_k = candidate_k or settings.rag_candidate_k
    expanded = expand_synonyms(query)
    embedding = get_embedding_provider()
    metrics.update(top_k=top_k, candidate_k=candidate_k, min_similarity=min_similarity,
                   embedding_model=embedding.model, embedding_dimension=embedding.dimension)
    qvector = embedding.embed([query])[0]
    tokens = set(tokenize_for_fts(expanded).split())
    base = select(DocumentChunk).where(DocumentChunk.version_id.in_(version_ids)).execution_options(populate_existing=True)
    chunks, dense, sparse = {}, [], []
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET LOCAL hnsw.ef_search = 64"))
        if db.scalar(text("SELECT 1 FROM pg_settings WHERE name='hnsw.iterative_scan'")):
            db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        def pg(sql, **params):
            return db.execute(text(sql).bindparams(bindparam("versions", expanding=True)),
                              {"versions": version_ids, "n": candidate_k, **params}).all()
        dense = [(r[0], 1-float(r[1])) for r in pg(
            "SELECT id, embedding_vec <=> CAST(:qvec AS vector) AS distance FROM document_chunk "
            "WHERE version_id IN :versions AND embedding_vec IS NOT NULL "
            "ORDER BY embedding_vec <=> CAST(:qvec AS vector),version_id,chunk_index,id LIMIT :n",
            qvec=format_pgvector(qvector))]
        if not dense:
            rows = db.scalars(base).all()
            chunks.update({c.id: c for c in rows})
            dense = sorted([(c.id, cosine(qvector, json.loads(c.embedding_json))) for c in rows],
                           key=lambda x: (-x[1], chunks[x[0]].version_id, chunks[x[0]].chunk_index, x[0]))[:candidate_k]
        if tokens:
            sparse = [(r[0], float(r[1])) for r in pg(
                "SELECT id, ts_rank_cd(search_tsv,to_tsquery('simple',:q)) AS score FROM document_chunk "
                "WHERE version_id IN :versions AND search_tsv @@ to_tsquery('simple',:q) "
                "ORDER BY score DESC,version_id,chunk_index,id LIMIT :n", q=" | ".join(sorted(tokens)))]
        ids = {cid for cid, _ in dense+sparse}
        chunks.update({c.id: c for c in db.scalars(base.where(DocumentChunk.id.in_(ids)))})
    else:
        rows = db.scalars(base.order_by(DocumentChunk.version_id, DocumentChunk.chunk_index, DocumentChunk.id)).all()
        chunks = {c.id: c for c in rows}
        dense = sorted([(c.id, cosine(qvector, json.loads(c.embedding_json))) for c in rows],
                       key=lambda x: (-x[1], chunks[x[0]].version_id, chunks[x[0]].chunk_index, x[0]))[:candidate_k]
        terms = {c.id: Counter(tokenize_for_fts(c.content).split()) for c in rows}
        df = Counter(t for counts in terms.values() for t in counts)
        avg = sum(sum(c.values()) for c in terms.values()) / max(1, len(rows)) or 1
        for c in rows:
            counts = terms[c.id]
            score = sum(math.log(1+(len(rows)-df[t]+.5)/(df[t]+.5)) * counts[t]*2.2 /
                        (counts[t]+1.2*(.25+.75*sum(counts.values())/avg)) for t in tokens if counts[t])
            if score > 0:
                sparse.append((c.id, score))
        sparse.sort(key=lambda x: (-x[1], chunks[x[0]].version_id, chunks[x[0]].chunk_index, x[0]))
        sparse = sparse[:candidate_k]
    if not chunks:
        metrics["retrieval_ms"] = round((time.perf_counter()-began)*1000, 2)
        return RetrievalEvidence([], metrics)
    xrefs = []
    seeds = {cid for cid, _ in dense[:10]+sparse[:10]}
    edges = db.scalars(select(DocumentCrossRef).where(DocumentCrossRef.from_chunk_id.in_(seeds),
        DocumentCrossRef.resolved_doc_id.is_not(None)).order_by(DocumentCrossRef.id)).all()
    for edge in edges:
        versions = db.scalars(select(DocumentVersion).join(Document).where(
            DocumentVersion.document_id == edge.resolved_doc_id, DocumentVersion.id.in_(version_ids),
            DocumentVersion.status == "published", Document.scope == "campus").order_by(DocumentVersion.version_no.desc())).all()
        if not versions or not edge.target_article:
            continue
        targets = db.scalars(select(DocumentChunk).where(DocumentChunk.version_id == versions[0].id)
                             .order_by(DocumentChunk.chunk_index, DocumentChunk.id)).all()
        matches = [c for c in targets if edge.target_article in (c.heading_path or "")]
        if not matches:
            matches = [c for c in targets if c.content.startswith(edge.target_article) or
                       any(edge.target_article+s in c.content for s in (" ", "　"))]
        if matches and matches[0].id not in xrefs:
            c = matches[0]; chunks[c.id] = c; xrefs.append(c.id)
        if len(xrefs) >= 10:
            break
    scores = Counter()
    for route in ([cid for cid, _ in dense], [cid for cid, _ in sparse], xrefs):
        for rank, cid in enumerate(route, 1):
            scores[cid] += 1/(60+rank)
    dense_scores, sparse_scores = dict(dense), dict(sparse)
    ordered = sorted(scores, key=lambda cid: (-round(scores[cid],12), -round(dense_scores.get(cid,0),6),
        -round(sparse_scores.get(cid,0),6), chunks[cid].version_id, chunks[cid].chunk_index, cid))[:min(25,candidate_k)]
    metrics["raw_candidate_count"] = len(ordered)
    evidence = []
    version_digests = {}
    for rank, cid in enumerate(ordered):
        chunk = chunks[cid]
        version = db.get(DocumentVersion, chunk.version_id)
        document = db.get(Document, version.document_id)
        if version.id not in version_digests:
            version_digests[version.id] = (row_digest(version), row_digest(document))
        similarity = dense_scores.get(cid, cosine(qvector,json.loads(chunk.embedding_json)))
        qgrams, cgrams = content_grams(query), content_grams(chunk.content)
        coverage = len(qgrams & cgrams) / max(1,len(qgrams))
        eq_query = equivalent_text(query)
        eq_chunk = equivalent_text(chunk.content)
        eq_tokens = set(re.findall(r"synonym\d+", eq_query))
        if eq_tokens:
            # Group equivalence applies only to an actually shared group, never arbitrary expansions.
            other = {t for t in tokenize_for_fts(re.sub(r"synonym\d+", " ", eq_query)).split()
                     if not any(ch in STOP_CHARS for ch in t)}
            matched = len(eq_tokens & set(re.findall(r"synonym\d+",eq_chunk)))
            coverage = max(coverage, (2*matched+len(other & content_grams(eq_chunk)))/(2*len(eq_tokens)+len(other) or 1))
        evidence.append({
                "source_id": f"S{len(evidence) + 1}",
                "chunk_id": chunk.id,
                "version_id": version.id,
                "version_no": version.version_no,
                "build_id": version.id,
                "text": chunk.content,
                "title": document.title,
                "publisher": version.publisher,
                "locator": json.loads(chunk.locator_json or "{}"),
                "heading_path": chunk.heading_path,
                "raw_distance": round(1 - similarity, 4),
                "similarity": round(similarity, 4),
                "coverage": round(coverage, 4),
                "rank": rank,
                "scope": document.scope,
                "is_demo": document.is_demo,
                "rrf_score": scores[cid], "sparse_score": sparse_scores.get(cid,0),
                "section_id": chunk.section_id, "via_xref": cid in xrefs,
            })
    metrics["retrieval_ms"] = round((time.perf_counter()-began)*1000,2)
    if before_rerank is not None:
        for item in evidence:
            parent = db.get(DocumentSection, item["section_id"]) if item["section_id"] else None
            item["_fingerprint"] = evidence_digest(version_digests[item["version_id"]],
                                                   [chunks[item["chunk_id"]]], parent)
        before_rerank(evidence)
    reranker = get_reranker()
    tick = time.perf_counter()
    reranked = reranker.rerank(query, evidence, len(evidence))
    metrics.update(reranker=type(reranker).__name__, rerank_model=getattr(reranker, "model", None),
                   rerank_ms=round((time.perf_counter()-tick)*1000,2),
                   rerank_fallback=bool(reranker.used_fallback))
    real = isinstance(reranker, OpenAICompatibleReranker) and not reranker.used_fallback
    metrics["top1_rerank"] = reranked[0].get("rerank_score") if real and reranked else None
    if real and (not reranked or reranked[0].get("rerank_score",0) < RERANK_SCORE_THRESHOLD):
        metrics["gate_reason"] = "RERANK_THRESHOLD"
        return RetrievalEvidence([], metrics)
    def passes(item):
        cov, sim = item["coverage"], item["similarity"]
        return real or cov >= COVERAGE_STRONG or (cov >= COVERAGE_MIN and sim >= SIM_MIN and
            _longest_common(query,item["text"]) >= LONG_PHRASE) or (cov >= COVERAGE_WITH_SIM and sim >= SIM_WITH_COVERAGE)
    accepted = [i for i in reranked if (min_similarity <= 0 or i["similarity"] > min_similarity) and passes(i)]
    # A verified citation edge may supply its target only if a direct hit passes the gate.
    if accepted:
        accepted = [i for i in reranked if i in accepted or i["via_xref"]]
    result, parents, budget = [], {}, 3500
    for item in accepted:
        section_id = item["section_id"]
        if section_id is not None and section_id in parents:
            primary = next(i for i in result if i["section_id"] == section_id)
            child = chunks[item["chunk_id"]]
            primary["matched_spans"].append({"chunk_id": child.id, "start": child.span_start, "end": child.span_end})
            continue
        if len(result) >= top_k or budget <= 0:
            break
        parent = db.get(DocumentSection, section_id, populate_existing=True) if section_id else None
        body = parent.content if parent and parent.version_id == item["version_id"] else item["text"]
        header = f"《{item['title']}》（{item['publisher']}）· {item['heading_path']}\n"
        available = budget-len(header)-8  # reserve source numbering and separators
        if available < len(item["text"]):
            continue
        if len(body) > available:
            center = max(0,body.find(item["text"]))
            start = max(0,min(center-(available-len(item["text"]))//2,len(body)-available))
            body = body[start:start+available]
        item["llm_context"] = header+body
        budget -= len(item["llm_context"])+8
        child = chunks[item["chunk_id"]]
        item["matched_spans"] = [{"chunk_id": child.id, "start": child.span_start, "end": child.span_end}]
        if section_id:
            parents[section_id] = parent
            item["locator"] = {**item["locator"], "section_id": section_id}
        item["source_id"] = f"S{len(result)+1}"
        result.append(item)
    # Use the rows that supplied the prompt. A fresh read here could silently
    # bless a different build that committed while reranking was in progress.
    for item in result:
        children = [chunks[span["chunk_id"]] for span in item["matched_spans"]]
        item["_fingerprint"] = evidence_digest(version_digests[item["version_id"]], children,
                                               parents.get(item["section_id"]))
    metrics.update(retrieval_count=len(result), gate_reason="ACCEPTED" if result else "RELEVANCE_GATE")
    return RetrievalEvidence(result, metrics)
