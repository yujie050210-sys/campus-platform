"""切分：目标 600 中文字符、重叠 80，单片段硬上限 1200。

优先在句号/分号/换行处断开，保留标题路径，不强行截断表格行。
"""
from __future__ import annotations

import hashlib
import re

from app.rag.parsing import ParsedDocument, Segment

TARGET = 600
OVERLAP = 80
HARD_LIMIT = 1200

_SENTENCE_RE = re.compile(r"[^。！？；\n]+[。！？；]?")


def _sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENTENCE_RE.findall(text) if p.strip()]
    return parts or [text.strip()]


def _hard_split(sentence: str, limit: int) -> list[str]:
    if len(sentence) <= limit:
        return [sentence]
    return [sentence[i : i + limit] for i in range(0, len(sentence), limit)]


def split_document(document: ParsedDocument) -> list[dict]:
    chunks: list[dict] = []
    for segment in document.segments:
        _chunk_segment(segment, chunks)
    return chunks


def _chunk_segment(segment: Segment, chunks: list[dict]) -> None:
    """片段序号始终取当前列表长度，保证整篇文档内 0 起连续，跨段不跳号。"""
    buffer = ""
    for sentence in _sentences(segment.text):
        for piece in _hard_split(sentence, HARD_LIMIT):
            candidate = f"{buffer}{piece}"
            if len(candidate) > TARGET and buffer:
                chunks.append(_build(buffer, segment, len(chunks)))
                tail = buffer[-OVERLAP:] if len(buffer) > OVERLAP else buffer
                buffer = tail + piece
            else:
                buffer = candidate
    if buffer.strip():
        chunks.append(_build(buffer, segment, len(chunks)))


def _build(text: str, segment: Segment, index: int) -> dict:
    content = text.strip()
    return {
        "chunk_index": index,
        "content": content,
        "heading_path": segment.heading_path,
        "locator": {**segment.locator, "heading_path": segment.heading_path},
        "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
    }
