"""检索：向量候选 + 词频证据门控 + 数据库归属二次校验。

Chroma 可在同一 Evidence 结构背后替换；当前实现从 MySQL 读取片段向量，
在 Python 内计算相似度。证据门控是本项目在 Mock 语料上标定的保守规则：
命中不足时返回空结果，由会话层输出“拒答”，而不是用弱相关片段拼答案。
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models import Document, DocumentChunk, DocumentVersion
from app.rag.embedding import cosine, provider

STOP_CHARS = set("的了是在和与有着过吗呢吧啊什么怎么多少请问我你他她它们这那个可以需要及或为就都也很还从对把被让给到")
# 门控阈值在演示语料上标定，属于工程起点，不是通用安全值
COVERAGE_STRONG = 0.45
COVERAGE_MIN = 0.25
COVERAGE_WITH_SIM = 0.26
SIM_WITH_COVERAGE = 0.22
LONG_PHRASE = 3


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


def _version_meta(db: Session, version: DocumentVersion) -> tuple[str, str, bool, str]:
    document = db.get(Document, version.document_id)
    return (
        document.title if document else "未命名文档",
        version.publisher,
        bool(document.is_demo if document else False),
        document.scope if document else "campus",
    )


def retrieve(
    db: Session,
    query: str,
    version_ids: list[int],
    top_k: int | None = None,
    candidate_k: int | None = None,
    min_similarity: float = 0.0,
) -> list[dict]:
    if not version_ids:
        return []
    top_k = top_k or settings.rag_top_k
    candidate_k = candidate_k or settings.rag_candidate_k

    chunks = db.scalars(
        select(DocumentChunk)
        .where(DocumentChunk.version_id.in_(version_ids))
        .order_by(DocumentChunk.version_id, DocumentChunk.chunk_index)
    ).all()
    if not chunks:
        return []

    gram_map = {c.id: content_grams(c.content) for c in chunks}
    frequency: Counter = Counter()
    for grams in gram_map.values():
        frequency.update(grams)
    total = max(1, len(chunks))

    def idf(gram: str) -> float:
        return math.log((total + 1) / (frequency.get(gram, 0) + 1)) + 1

    query_grams = content_grams(query)
    total_weight = sum(idf(g) for g in query_grams) or 1.0

    query_vector = provider.embed([query])[0]
    scored: list[tuple[float, float, DocumentChunk]] = []
    for chunk in chunks:
        vector = json.loads(chunk.embedding_json or "[]")
        similarity = cosine(query_vector, vector)
        matched = query_grams & gram_map[chunk.id]
        coverage = sum(idf(g) for g in matched) / total_weight if query_grams else 0.0
        scored.append((coverage, similarity, chunk))

    def passes(coverage: float, similarity: float, chunk: DocumentChunk) -> bool:
        if coverage >= COVERAGE_STRONG:
            return True
        if coverage >= COVERAGE_MIN and similarity >= 0.2 and _longest_common(query, chunk.content) >= LONG_PHRASE:
            return True
        if coverage >= COVERAGE_WITH_SIM and similarity >= SIM_WITH_COVERAGE:
            return True
        return False

    scored.sort(key=lambda item: (0.65 * item[0] + 0.35 * item[1]), reverse=True)
    shortlist = scored[:candidate_k]

    version_cache: dict[int, DocumentVersion] = {}
    evidence: list[dict] = []
    for rank, (coverage, similarity, chunk) in enumerate(shortlist):
        if similarity <= min_similarity:
            continue
        if len(evidence) >= top_k:
            break
        if not passes(coverage, similarity, chunk):
            continue
        version = version_cache.get(chunk.version_id)
        if version is None:
            version = db.get(DocumentVersion, chunk.version_id)
            if version is None:
                continue
            version_cache[chunk.version_id] = version
        title, publisher, is_demo, scope = _version_meta(db, version)
        evidence.append(
            {
                "source_id": f"S{len(evidence) + 1}",
                "chunk_id": chunk.id,
                "version_id": version.id,
                "version_no": version.version_no,
                "build_id": version.id,
                "text": chunk.content,
                "title": title,
                "publisher": publisher,
                "locator": json.loads(chunk.locator_json or "{}"),
                "heading_path": chunk.heading_path,
                "raw_distance": round(1 - similarity, 4),
                "similarity": round(similarity, 4),
                "coverage": round(coverage, 4),
                "rank": rank,
                "scope": scope,
                "is_demo": is_demo,
            }
        )
    return evidence
