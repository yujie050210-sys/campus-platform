"""文档解析：保留可核验的定位信息。

PDF 使用物理页码（从 1 开始）；DOCX/Markdown/TXT 使用标题路径 + 段落锚点，
不生成虚假页码。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Callable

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


def parse_document(path: Path, file_type: str, *, ocr_fn: Callable[[Path, int], str] | None = None) -> ParsedDocument:
    suffix = f".{file_type.lower().lstrip('.')}"
    if suffix not in SUPPORTED:
        raise AppError("UNSUPPORTED_TYPE", "仅支持文本 PDF、DOCX、Markdown、TXT", 422)
    if suffix == ".pdf":
        return _parse_pdf(path, ocr_fn)
    if suffix == ".docx":
        return _parse_docx(path)
    return _parse_text(path, markdown=suffix in {".md", ".markdown"})


def _parse_pdf(path: Path, ocr_fn=None) -> ParsedDocument:
    import pdfplumber
    from app.rag.pdf_tables import page_blocks, strip_running_bands

    doc = ParsedDocument(title=path.stem)
    pages = []
    with pdfplumber.open(path) as reader:
        doc.page_count = len(reader.pages)
        for number, page in enumerate(reader.pages, 1):
            count = sum(len(c.get("text", "").strip()) for c in page.chars)
            scanned = count == 0 or count < 20 and bool(page.images)
            blocks = page_blocks(page) if not scanned else []
            if scanned:
                text = (ocr_fn(path, number) or "").strip() if ocr_fn else ""
                if text:
                    blocks = [{"text": text, "type": "page", "bbox": (0, 0, page.width, page.height), "ocr": True}]
                else:
                    doc.needs_ocr = True
            pages.append({"width": page.width, "height": page.height, "blocks": blocks})
            page.close()
    strip_running_bands(pages)
    table_index = 0
    for number, page in enumerate(pages, 1):
        for index, block in enumerate(page["blocks"]):
            locator = {"type": block["type"], "page": number, "block_index": index,
                       "bbox": [round(v, 1) for v in block["bbox"]],
                       "page_width": round(page["width"], 1), "page_height": round(page["height"], 1)}
            if block.get("ocr"):
                locator["ocr"] = True
            if block["type"] == "table":
                locator.update(table_index=table_index, rows=block["rows"], cols=block["cols"])
                table_index += 1
            doc.segments.append(Segment(block["text"], f"第 {number} 页", locator, number))
    return doc


def _parse_docx(path: Path) -> ParsedDocument:
    from docx import Document as DocxDocument
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    from app.rag.pdf_tables import markdown_table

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

    table_index = 0
    blocks = list(document.element.body.iterchildren())
    for index, element in enumerate(blocks):
        if element.tag.endswith("}tbl"):
            flush(index + 1)
            rows, merged = _docx_table_rows(Table(element, document))
            text, count, cols = markdown_table(rows)
            if text:
                doc.segments.append(Segment(text, " / ".join(h for _, h in heading_stack) or path.stem,
                    {"type": "table", "table_index": table_index, "paragraph": index,
                     "rows": count, "cols": cols, "merged_cells": merged}))
                table_index += 1
            continue
        if not element.tag.endswith("}p"):
            continue
        paragraph = Paragraph(element, document)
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
    flush(len(blocks))
    return doc


def _docx_table_rows(table) -> tuple[list[list[str]], bool]:
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    from docx.oxml.ns import qn

    rows, vertical = [], {}
    merged = False
    for row in table._tbl.tr_lst:
        cells = []
        for tc in row.tc_lst:
            parts = []
            for child in tc.iterchildren():
                if child.tag == qn("w:p"):
                    parts.append(Paragraph(child, table).text)
                elif child.tag == qn("w:tbl"):
                    nested, _ = _docx_table_rows(Table(child, table))
                    parts.extend(cell for r in nested for cell in r if cell.strip())
            text = "; ".join(p for p in parts if p.strip())
            props = tc.tcPr
            span = props.find(qn("w:gridSpan")) if props is not None else None
            span = int(span.get(qn("w:val"))) if span is not None else 1
            merge = props.find(qn("w:vMerge")) if props is not None else None
            col = len(cells)
            if merge is not None:
                merged = True
                if merge.get(qn("w:val")) != "restart":
                    text = vertical.get(col, "")
                for slot in range(span):
                    vertical[col + slot] = text if slot == 0 else ""
            else:
                for slot in range(span):
                    vertical.pop(col + slot, None)
            merged = merged or span > 1
            cells.extend([text] + [""] * (span - 1))
        rows.append(cells)
    return rows, merged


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
