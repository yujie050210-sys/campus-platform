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


PARENT_TARGET = 1000
PARENT_MAX = 1400
CHILD_TARGET = 320
CHILD_OVERLAP = 50
CHILD_HARD_LIMIT = 600
_ARTICLE_RE = re.compile(r"^(?:第[一二三四五六七八九十百千0-9]+[章节条款]|（[一二三四五六七八九十0-9]+）|[一二三四五六七八九十]+、)")
_REFERENCE_RE = re.compile(r"《([^《》\n]{2,60})》(?:\s*第([一二三四五六七八九十百千0-9]+)[条款章])?")


def _text_ranges(text: str, target: int, hard: int, overlap: int = 0):
    """Yield original-string spans; overlap contains only complete sentences."""
    matches = list(_SENTENCE_RE.finditer(text))
    ends = [m.end() for m in matches]
    starts = [m.start() for m in matches]
    start = 0
    while start < len(text):
        remaining = len(text) - start
        if remaining <= target:
            end = len(text)
        else:
            candidates = [n for n in ends if start < n <= start + target]
            end = candidates[-1] if candidates else min(start + target, len(text))
            # Prefer an intact next sentence if it fits the hard limit.
            if not candidates:
                next_end = next((n for n in ends if n > start), len(text))
                if next_end - start <= hard:
                    end = next_end
        left, right = start, end
        while left < right and text[left].isspace():
            left += 1
        while right > left and text[right - 1].isspace():
            right -= 1
        if right > left:
            yield left, right
        if end == len(text):
            break
        budget = min(overlap, (right - left) // 2)
        aligned = [n for n in starts if max(left + 1, end - budget) <= n < end]
        start = aligned[0] if aligned else end


def _table_parent_parts(text: str):
    lines = text.splitlines()
    if len(text) <= PARENT_MAX or len(lines) < 3:
        yield text
        return
    header = "\n".join(lines[:2])
    current = header
    for row in lines[2:]:
        if len(current) + len(row) + 1 > PARENT_MAX and current != header:
            yield current
            current = header
        current += "\n" + row
    if current != header:
        yield current


def _table_child_ranges(text: str):
    if len(text) <= CHILD_HARD_LIMIT:
        yield 0, len(text)
        return
    lines = text.splitlines(keepends=True)
    start = offset = 0
    for line in lines:
        if offset - start + len(line.rstrip("\n")) > CHILD_HARD_LIMIT and offset > start:
            yield start, offset - (1 if text[offset - 1:offset] == "\n" else 0)
            start = offset
        offset += len(line)
    if offset > start:
        yield start, len(text)


def split_hierarchy(document: ParsedDocument) -> tuple[list[dict], list[dict]]:
    sections, chunks = [], []

    def add(text, segment, merge=False):
        if merge and sections:
            section = sections[-1]
            start = len(section["content"]) + 1
            section["content"] += "\n" + text
            section["_sources"].append((start, len(section["content"]), dict(segment.locator)))
            section["char_count"] = len(section["content"])
        else:
            sections.append({"section_index": len(sections), "content": text,
                             "heading_path": segment.heading_path, "locator": dict(segment.locator),
                             "char_count": len(text), "_sources": [(0, len(text), dict(segment.locator))]})

    for segment in document.segments:
        text = segment.text.strip()
        if not text:
            continue
        if segment.locator.get("type") == "table":
            for part in _table_parent_parts(text):
                add(part, segment)
            continue
        # Keep article starts intact, including starts within one Segment.
        lines = text.splitlines(keepends=True)
        units, current = [], ""
        for line in lines:
            if _ARTICLE_RE.match(line.lstrip()) and len(current) >= 300:
                units.append(current.strip()); current = ""
            current += line
        if current.strip():
            units.append(current.strip())
        for unit in units:
            for left, right in _text_ranges(unit, PARENT_TARGET, PARENT_MAX):
                piece = unit[left:right]
                last = sections[-1] if sections else None
                merge = bool(last and last["heading_path"] == segment.heading_path and
                             last["locator"].get("type") != "table" and
                             len(last["content"]) < PARENT_TARGET and
                             len(last["content"]) + len(piece) + 1 <= PARENT_MAX and
                             not (_ARTICLE_RE.match(piece) and len(last["content"]) >= 300))
                add(piece, segment, merge)

    for section in sections:
        text = section["content"]
        is_table = section["locator"].get("type") == "table"
        # Parent aggregation must not erase source paragraph evidence granularity.
        # Each child remains a substring of its parent, within one source span.
        ranges = (_table_child_ranges(text) if is_table else
                  ((a + left, a + right) for a, b, _ in section["_sources"]
                   for left, right in _text_ranges(text[a:b], CHILD_TARGET, CHILD_HARD_LIMIT, CHILD_OVERLAP)))
        for left, right in ranges:
            content = text[left:right]
            source = next((loc for a, b, loc in section["_sources"] if a <= left < b), section["locator"])
            locator = {**source, "heading_path": section["heading_path"], "section_index": section["section_index"],
                       "span_start": left, "span_end": right}
            if is_table and left:
                locator["table_header"] = "\n".join(text.splitlines()[:2])
            refs = list(dict.fromkeys(_REFERENCE_RE.findall(content)))
            chunks.append({"chunk_index": len(chunks), "section_index": section["section_index"],
                           "span_start": left, "span_end": right, "content": content,
                           "heading_path": section["heading_path"], "locator": locator,
                           "content_hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                           "cross_refs": [{"target_doc_title": title, "target_article": article, "relation": "cites"}
                                          for title, article in refs]})
        section.pop("_sources")
    return sections, chunks
