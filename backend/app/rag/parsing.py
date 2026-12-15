"""文档解析：保留可核验的定位信息。

PDF 使用物理页码（从 1 开始）；DOCX/Markdown/TXT 使用标题路径 + 段落锚点，
不生成虚假页码。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from collections.abc import Callable
import json
import os
import subprocess
import sys
import zipfile

from app.core.errors import AppError

SUPPORTED = {".pdf", ".docx", ".md", ".markdown", ".txt"}
PDF_MAX_PAGES = 500
PARSE_TIMEOUT_SECONDS = 30.0
DOCX_MAX_EXPANDED_BYTES = 64 * 1024 * 1024
MAX_EXTRACTED_CHARS = 8 * 1024 * 1024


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
    missing_pages: list[int] = field(default_factory=list)
    truncated: bool = False

    @property
    def char_count(self) -> int:
        return sum(len(s.text) for s in self.segments)


def parse_document(path: Path, file_type: str, *, ocr_fn: Callable[[Path, int], str] | None = None) -> ParsedDocument:
    """Production parsing runs in a killable child with no database imports.

    An explicitly supplied OCR callback is an in-process adapter hook, used by
    parser unit tests. Ingestion never supplies callbacks and always has the
    hard process deadline below.
    """
    if ocr_fn is not None:
        return _parse_document(path, file_type, ocr_fn=ocr_fn)
    result = _run_worker(path, file_type)
    try:
        document = result["document"]
        document["segments"] = [Segment(**segment) for segment in document["segments"]]
        return ParsedDocument(**document)
    except (ValueError, KeyError, TypeError) as exc:
        raise AppError("DOCUMENT_PARSE_FAILED", "资料解析结果无效", 422) from exc


def pdf_page_count(path: Path) -> int:
    return _run_worker(path, "pdf", count_only=True)["page_count"]


def _run_worker(path: Path, file_type: str, *, count_only: bool = False) -> dict:
    request = {"path": str(path.resolve()), "file_type": file_type, "count_only": count_only}
    keep = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT")
    worker_env = {name: os.environ[name] for name in keep if name in os.environ}
    worker_env["PYTHONUTF8"] = "1"
    process = subprocess.Popen(
        [sys.executable, "-m", "app.rag.parsing"], cwd=Path(__file__).resolve().parents[2],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=worker_env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        try:
            output, _ = process.communicate(json.dumps(request).encode("utf-8"), timeout=PARSE_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.communicate()
            raise AppError("DOCUMENT_PARSE_TIMEOUT", f"资料解析超过 {PARSE_TIMEOUT_SECONDS:g} 秒上限", 422) from exc
        if process.returncode != 0:
            raise AppError("DOCUMENT_PARSE_FAILED", "资料解析进程未正常完成", 422)
        try:
            result = json.loads(output)
            if not result["ok"]:
                raise AppError(result["code"], result["message"], result["status"])
            return result
        except (ValueError, KeyError, TypeError) as exc:
            raise AppError("DOCUMENT_PARSE_FAILED", "资料解析结果无效", 422) from exc
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


def _parse_document(path: Path, file_type: str, *, ocr_fn=None) -> ParsedDocument:
    suffix = f".{file_type.lower().lstrip('.')}"
    if suffix not in SUPPORTED:
        raise AppError("UNSUPPORTED_TYPE", "仅支持文本 PDF、DOCX、Markdown、TXT", 422)
    if suffix == ".pdf":
        return _parse_pdf(path, ocr_fn)
    if suffix == ".docx":
        return _parse_docx(path)
    return _parse_text(path, markdown=suffix in {".md", ".markdown"})


def _worker_main() -> None:
    try:
        request = json.loads(sys.stdin.buffer.read())
        if request["count_only"]:
            from pypdf import PdfReader
            with Path(request["path"]).open("rb") as stream:
                count = len(PdfReader(stream, strict=False).pages)
            result = {"ok": True, "page_count": count}
        else:
            parsed = _parse_document(Path(request["path"]), request["file_type"])
            if parsed.char_count > MAX_EXTRACTED_CHARS:
                raise AppError("DOCUMENT_TEXT_BUDGET_EXCEEDED", "资料提取文本超过预算", 413)
            result = {"ok": True, "document": asdict(parsed)}
    except AppError as exc:
        result = {"ok": False, "code": exc.code, "message": exc.message, "status": exc.status_code}
    except Exception:
        result = {"ok": False, "code": "DOCUMENT_PARSE_FAILED", "message": "资料损坏或无法完整解析", "status": 422}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))


def require_complete_document(parsed: ParsedDocument, file_type: str) -> None:
    if parsed.truncated:
        raise AppError("DOCUMENT_INCOMPLETE", "资料内容被截断，不能构建或发布", 422)
    if parsed.needs_ocr:
        raise AppError("OCR_REQUIRED", "该 PDF 有未识别页面，需要完整 OCR 后重新上传", 422)
    if file_type.lower().lstrip(".") == "pdf":
        if parsed.page_count > PDF_MAX_PAGES:
            raise AppError("PDF_PAGE_LIMIT_EXCEEDED", "PDF 超过页数上限", 413)
        pages = {segment.page for segment in parsed.segments if segment.text.strip()}
        if parsed.page_count <= 0 or parsed.missing_pages or pages != set(range(1, parsed.page_count + 1)):
            raise AppError("DOCUMENT_INCOMPLETE", "PDF 存在缺页，不能构建或发布", 422)


def _parse_pdf(path: Path, ocr_fn=None) -> ParsedDocument:
    import pdfplumber
    from app.rag.pdf_tables import page_blocks, strip_running_bands

    with path.open("rb") as source:
        source.seek(max(0, path.stat().st_size - 1024))
        if b"%%EOF" not in source.read():
            raise AppError("DOCUMENT_INCOMPLETE", "PDF 文件尾缺失，请重新导出后上传", 422)
    doc = ParsedDocument(title=path.stem)
    pages = []
    with pdfplumber.open(path) as reader:
        doc.page_count = len(reader.pages)
        if doc.page_count > PDF_MAX_PAGES:
            raise AppError("PDF_PAGE_LIMIT_EXCEEDED", f"PDF 超过 {PDF_MAX_PAGES} 页上限", 413)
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
                    doc.missing_pages.append(number)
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

    _guard_docx_expansion(path)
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


def _guard_docx_expansion(path: Path) -> None:
    """Check both directory claims and streamed actual expansion for every part."""
    try:
        with zipfile.ZipFile(path) as archive:
            total = 0
            infos = archive.infolist()
            if len(infos) > 10000:
                raise AppError("DOCX_ZIP_BUDGET_EXCEEDED", "DOCX ZIP 成员数超过预算", 413)
            for info in infos:
                if info.file_size > DOCX_MAX_EXPANDED_BYTES or total + info.file_size > DOCX_MAX_EXPANDED_BYTES:
                    raise AppError("DOCX_ZIP_BUDGET_EXCEEDED", "DOCX 解压超过 64 MiB 上限", 413)
                expanded = 0
                with archive.open(info) as stream:
                    while True:
                        chunk = stream.read(min(64 * 1024, DOCX_MAX_EXPANDED_BYTES - total + 1))
                        if not chunk:
                            break
                        expanded += len(chunk)
                        total += len(chunk)
                        if expanded > DOCX_MAX_EXPANDED_BYTES or total > DOCX_MAX_EXPANDED_BYTES:
                            raise AppError("DOCX_ZIP_BUDGET_EXCEEDED", "DOCX 解压超过 64 MiB 上限", 413)
    except (zipfile.BadZipFile, RuntimeError, EOFError, OSError) as exc:
        raise AppError("DOCUMENT_PARSE_FAILED", "DOCX 容器损坏或无法完整解压", 422) from exc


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


if __name__ == "__main__":
    _worker_main()
