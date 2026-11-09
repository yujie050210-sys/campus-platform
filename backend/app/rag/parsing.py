"""文档解析：保留可核验的定位信息。

PDF 使用物理页码（从 1 开始）；DOCX/Markdown/TXT 使用标题路径 + 段落锚点，
不生成虚假页码。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.core.errors import AppError

SUPPORTED = {".pdf", ".docx", ".md", ".markdown", ".txt"}


@dataclass
class Segment:
    text: str
    heading_path: str
    locator: dict
    page: int | None = None


@dataclass
class ParsedDocument:
    segments: list[Segment] = field(default_factory=list)
    page_count: int = 0
    title: str = ""
    needs_ocr: bool = False

    @property
    def char_count(self) -> int:
        return sum(len(s.text) for s in self.segments)


def parse_document(path: Path, file_type: str) -> ParsedDocument:
    suffix = f".{file_type.lower().lstrip('.')}"
    if suffix not in SUPPORTED:
        raise AppError("UNSUPPORTED_TYPE", "仅支持文本 PDF、DOCX、Markdown、TXT", 422)
    if suffix == ".pdf":
        return _parse_pdf(path)
    if suffix == ".docx":
        return _parse_docx(path)
    return _parse_text(path, markdown=suffix in {".md", ".markdown"})


def _parse_pdf(path: Path) -> ParsedDocument:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    doc = ParsedDocument(page_count=len(reader.pages), title=path.stem)
    for number, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            doc.segments.append(
                Segment(text=text, heading_path=f"第 {number} 页", locator={"type": "page", "page": number}, page=number)
            )
    if not doc.segments:
        doc.needs_ocr = True
    return doc


def _parse_docx(path: Path) -> ParsedDocument:
    from docx import Document as DocxDocument

    document = DocxDocument(str(path))
    doc = ParsedDocument(title=path.stem)
    heading_stack: list[tuple[int, str]] = []
    buffer: list[str] = []
    buffer_start = 0

    def flush(next_index: int) -> None:
        nonlocal buffer, buffer_start
        text = "\n".join(t for t in buffer if t.strip()).strip()
        if text:
            doc.segments.append(
                Segment(
                    text=text,
                    heading_path=" / ".join(h for _, h in heading_stack) or path.stem,
                    locator={"type": "paragraph", "paragraph": buffer_start},
                )
            )
        buffer = []
        buffer_start = next_index

    for index, paragraph in enumerate(document.paragraphs):
        text = paragraph.text.strip()
        style = (paragraph.style.name or "").lower()
        level = 0
        if style.startswith("heading"):
            digits = "".join(c for c in style if c.isdigit())
            level = int(digits) if digits else 1
        elif style.startswith("标题"):
            digits = "".join(c for c in style if c.isdigit())
            level = int(digits) if digits else 1
        if level:
            flush(index)
            heading_stack = [(lv, h) for lv, h in heading_stack if lv < level]
            heading_stack.append((level, text))
            buffer_start = index + 1
            continue
        if not text:
            continue
        if not buffer:
            buffer_start = index
        buffer.append(text)
    flush(len(document.paragraphs))
    return doc


def _parse_text(path: Path, markdown: bool) -> ParsedDocument:
    content = path.read_text(encoding="utf-8", errors="replace")
    doc = ParsedDocument(title=path.stem)
    heading_stack: list[tuple[int, str]] = []
    buffer: list[str] = []
    buffer_start = 0

    lines = content.splitlines()
    for index, line in enumerate(lines):
        stripped = line.strip()
        is_heading = markdown and stripped.startswith("#")
        if is_heading:
            if buffer:
                doc.segments.append(
                    Segment(
                        text="\n".join(buffer).strip(),
                        heading_path=" / ".join(h for _, h in heading_stack) or path.stem,
                        locator={"type": "section", "paragraph": buffer_start + 1},
                    )
                )
                buffer = []
            level = len(stripped) - len(stripped.lstrip("#"))
            heading_stack = [(lv, h) for lv, h in heading_stack if lv < level]
            heading_stack.append((level, stripped.lstrip("# ").strip()))
            buffer_start = index + 1
            continue
        if not stripped:
            if buffer:
                doc.segments.append(
                    Segment(
                        text="\n".join(buffer).strip(),
                        heading_path=" / ".join(h for _, h in heading_stack) or path.stem,
                        locator={"type": "section" if markdown else "paragraph", "paragraph": buffer_start + 1},
                    )
                )
                buffer = []
            buffer_start = index + 1
            continue
        if not buffer:
            buffer_start = index
        buffer.append(stripped)
    if buffer:
        doc.segments.append(
            Segment(
                text="\n".join(buffer).strip(),
                heading_path=" / ".join(h for _, h in heading_stack) or path.stem,
                locator={"type": "section" if markdown else "paragraph", "paragraph": buffer_start + 1},
            )
        )
    return doc
