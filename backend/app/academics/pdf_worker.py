"""可终止 PDF worker：对象预算、主动内容拒绝、文字提取。

父进程通过 ``sys.executable -c`` 启动本模块，在 3.0s 硬期限内完成“启动 + 容器扫描
+ 提取”；超时直接 kill 并回收，不写任何临时文件。worker 只导入 pypdf 与标准库，
不导入 ``app.main``、不读 .env、不连接数据库，因此 Windows spawn 无全局配置副作用。

协议：stdin 收原始字节，stdout 输出单行 JSON：
``{"ok": true, "text": "..."}`` 或
``{"ok": false, "code": "...", "status": 400, "message": "..."}``。
父进程把失败映射为 ``AppError``，不向上暴露第三方异常文本。
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import threading
import zlib
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.core.errors import AppError

PDF_PARSE_TIMEOUT_SECONDS = 3.0
MAX_PDF_OBJECTS = 5000
MAX_DECODED_STREAM_BYTES = 32 * 1024 * 1024
MAX_NESTING_DEPTH = 64
MAX_CONTAINER_ELEMENTS = 10000
MAX_PAGES = 30
MAX_EXTRACTED_CHARS = 200000
MAX_URI_ANNOTATIONS = 200
MIN_NON_WHITESPACE_CHARS = 10

_ACTIVE_KEYS = frozenset(
    {
        "/JS",
        "/JavaScript",
        "/OpenAction",
        "/AA",
        "/Launch",
        "/SubmitForm",
        "/ImportData",
        "/GoToR",
        "/GoToE",
        "/RichMedia",
        "/XFA",
    }
)
_ATTACHMENT_KEYS = frozenset({"/EF", "/AF", "/EmbeddedFiles"})
_ACTIVE_NAMES = _ACTIVE_KEYS | frozenset({"/Filespec"})


class PdfFailure(Exception):
    def __init__(self, code: str, status: int, message: str) -> None:
        self.code = code
        self.status = status
        self.message = message
        super().__init__(message)


def _fail(code: str, status: int, message: str) -> None:
    raise PdfFailure(code, status, message)


def _entry_set(reader: Any) -> set[tuple[int, int]]:
    """展开 generation 字典 + xref_objStm；同一 (gen,objid) 只计一次。"""
    entries: set[tuple[int, int]] = set()
    for generation, objects in (getattr(reader, "xref", None) or {}).items():
        for objid in objects:
            entries.add((int(generation), int(objid)))
    for objid in (getattr(reader, "xref_objStm", None) or {}):
        entries.add((0, int(objid)))
    for generation, objects in (getattr(reader, "xref_free_entry", None) or {}).items():
        for objid in objects:
            entries.add((int(generation), int(objid)))
    return entries


def _is_free(reader: Any, generation: int, objid: int) -> bool:
    free = getattr(reader, "xref_free_entry", None) or {}
    return bool(free.get(generation, {}).get(objid))


def _decoded_length(reader: Any, obj: Any, remaining: int) -> int:
    from pypdf.generic import ArrayObject, IndirectObject, NameObject

    filters = obj.get("/Filter")
    if isinstance(filters, IndirectObject):
        filters = reader.get_object(filters)
    if isinstance(filters, NameObject):
        names = [str(filters)]
    elif isinstance(filters, ArrayObject):
        names = [str(item) for item in filters]
    elif filters is None:
        names = []
    else:
        names = [str(filters)]
    raw = getattr(obj, "_data", None)
    if not names:
        length = len(raw) if isinstance(raw, (bytes, bytearray)) else len(obj.get_data())
        if length > remaining:
            _fail("PDF_STREAM_BUDGET_EXCEEDED", 413, "PDF 解码流总量超出预算")
        return length
    if names == ["/FlateDecode"] and isinstance(raw, (bytes, bytearray)):
        decompressor = zlib.decompressobj()
        try:
            output = decompressor.decompress(raw, remaining + 1)
        except zlib.error as exc:
            raise PdfFailure("PDF_INVALID", 400, "PDF 压缩流损坏") from exc
        if len(output) > remaining or decompressor.unconsumed_tail:
            _fail("PDF_STREAM_BUDGET_EXCEEDED", 413, "PDF 解码流总量超出预算")
        return len(output)
    length = len(obj.get_data())
    if length > remaining:
        _fail("PDF_STREAM_BUDGET_EXCEEDED", 413, "PDF 解码流总量超出预算")
    return length


def _check_nesting_depth(reader: Any, objects: list[Any]) -> None:
    """按每个入口对象、每条当前路径独立计算嵌套深度。

    深度是“简单路径上的容器/间接跳数”，因此不能把受当前 ``active`` 祖先截短的
    结果写进全局 memo 再给其他入口复用：有环图中，祖先截短值会系统性低估其他
    入口的真实简单路径深度（231 个不同字典容器可绕过 ≤64）。这里对每个入口从
    空路径重新做有界 DFS，只用当前路径的 ``active`` 防环；一旦深度超过预算立即
    413。worker 仍有 3.0s 硬期限兜底。
    """
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, StreamObject

    def walk(value: Any, depth: int, active: set[tuple[str, Any]]) -> None:
        if isinstance(value, IndirectObject):
            key: tuple[str, Any] = ("ref", value.idnum, value.generation)
            if key in active:
                return
            depth += 1
            if depth > MAX_NESTING_DEPTH:
                _fail("PDF_NESTING_TOO_DEEP", 413, "PDF 对象嵌套深度超出预算")
            try:
                resolved = reader.get_object(value)
            except PdfFailure:
                raise
            except Exception as exc:  # pragma: no cover - 依赖第三方异常类型
                raise PdfFailure("PDF_INVALID", 400, "PDF 对象无法解析") from exc
            active.add(key)
            try:
                walk(resolved, depth, active)
            finally:
                active.discard(key)
            return
        if isinstance(value, (StreamObject, DictionaryObject, ArrayObject)):
            key = ("obj", id(value))
            if key in active:
                return
            depth += 1
            if depth > MAX_NESTING_DEPTH:
                _fail("PDF_NESTING_TOO_DEEP", 413, "PDF 对象嵌套深度超出预算")
            active.add(key)
            try:
                if isinstance(value, ArrayObject):
                    children = list(value)
                else:
                    children = list(value.values())
                for child in children:
                    walk(child, depth, active)
            finally:
                active.discard(key)

    for obj in objects:
        walk(obj, 0, set())


def _scan_objects(reader: Any) -> None:
    from pypdf.generic import (
        ArrayObject,
        DictionaryObject,
        IndirectObject,
        NameObject,
        StreamObject,
    )

    entries = _entry_set(reader)
    if len(entries) > MAX_PDF_OBJECTS:
        _fail("PDF_TOO_MANY_OBJECTS", 413, "PDF 对象总数超出预算")

    objects: list[Any] = []
    for generation, objid in sorted(entries):
        if _is_free(reader, generation, objid):
            continue
        try:
            if generation == 0:
                obj = reader.get_object(objid)
            else:
                obj = reader.get_object(IndirectObject(objid, generation, reader))
        except Exception as exc:  # pragma: no cover - 依赖第三方异常类型
            raise PdfFailure("PDF_INVALID", 400, "PDF 对象无法解析") from exc
        objects.append(obj)

    total_decoded = 0
    for obj in objects:
        if isinstance(obj, StreamObject):
            remaining = MAX_DECODED_STREAM_BYTES - total_decoded
            # 冻结 §6.3：上限是闭区间。remaining == 0 时仍要把对象交给
            # _decoded_length：0 字节流合法，任何正增量由 length > remaining 拒绝。
            total_decoded += _decoded_length(reader, obj, remaining)

    _check_nesting_depth(reader, objects)

    seen: set[tuple[int, int]] = set()
    stack: list[tuple[Any, int]] = [(obj, 0) for obj in objects]
    while stack:
        value, depth = stack.pop()
        if depth > MAX_NESTING_DEPTH:
            _fail("PDF_NESTING_TOO_DEEP", 413, "PDF 对象嵌套深度超出预算")
        if isinstance(value, IndirectObject):
            key = (value.idnum, value.generation)
            if key in seen:
                continue
            seen.add(key)
            try:
                resolved = reader.get_object(value)
            except Exception as exc:  # pragma: no cover - 依赖第三方异常类型
                raise PdfFailure("PDF_INVALID", 400, "PDF 对象无法解析") from exc
            stack.append((resolved, depth + 1))
            continue
        if isinstance(value, StreamObject) or isinstance(value, DictionaryObject):
            if len(value) > MAX_CONTAINER_ELEMENTS:
                _fail("PDF_CONTAINER_TOO_LARGE", 413, "PDF 字典元素超出预算")
            for key_obj, child in value.items():
                key_name = str(key_obj)
                if key_name in _ACTIVE_KEYS:
                    _fail("PDF_ACTIVE_CONTENT_FORBIDDEN", 400, "PDF 含本批不支持的主动内容")
                if key_name in _ATTACHMENT_KEYS:
                    _fail("PDF_ATTACHMENT_FORBIDDEN", 400, "PDF 不允许附件")
                if key_name == "/Type" and str(child) == "/Filespec":
                    _fail("PDF_ATTACHMENT_FORBIDDEN", 400, "PDF 不允许附件")
                if isinstance(child, NameObject) and str(child) in _ACTIVE_NAMES:
                    _fail("PDF_ACTIVE_CONTENT_FORBIDDEN", 400, "PDF 含本批不支持的主动内容")
                stack.append((child, depth + 1))
            continue
        if isinstance(value, ArrayObject):
            if len(value) > MAX_CONTAINER_ELEMENTS:
                _fail("PDF_CONTAINER_TOO_LARGE", 413, "PDF 数组元素超出预算")
            for child in value:
                stack.append((child, depth + 1))

    try:
        attachments = reader.attachments
    except Exception as exc:  # pragma: no cover - 依赖第三方异常类型
        raise PdfFailure("PDF_INVALID", 400, "PDF 附件树无法解析") from exc
    if attachments:
        _fail("PDF_ATTACHMENT_FORBIDDEN", 400, "PDF 不允许附件")


def _count_uri_annotations(reader: Any, pages: list[Any]) -> int:
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject

    def resolve(value: Any) -> Any:
        return reader.get_object(value) if isinstance(value, IndirectObject) else value

    count = 0
    for page in pages:
        annots = resolve(page.get("/Annots"))
        if not isinstance(annots, ArrayObject):
            continue
        for entry in annots:
            annot = resolve(entry)
            if not isinstance(annot, DictionaryObject):
                continue
            if str(annot.get("/Subtype")) != "/Link":
                continue
            action = resolve(annot.get("/A"))
            if isinstance(action, DictionaryObject) and str(action.get("/S")) == "/URI":
                count += 1
    return count


def parse_pdf_bytes(data: bytes, *, flexible: bool = False) -> dict[str, Any]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
    except Exception as exc:  # pragma: no cover - 依赖第三方异常类型
        raise PdfFailure("PDF_INVALID", 400, "PDF 无法解析") from exc
    try:
        if reader.is_encrypted:
            _fail("PDF_ENCRYPTED_UNSUPPORTED", 400, "不支持加密 PDF")
        pages = list(reader.pages)
    except PdfFailure:
        raise
    except Exception as exc:  # pragma: no cover - 依赖第三方异常类型
        raise PdfFailure("PDF_INVALID", 400, "PDF 页面树无法解析") from exc
    if not pages:
        _fail("PDF_NO_PAGES", 422, "PDF 没有可提取页面")
    if len(pages) > MAX_PAGES:
        _fail("PDF_TOO_MANY_PAGES", 413, "PDF 页数超出预算")

    _scan_objects(reader)
    if _count_uri_annotations(reader, pages) > MAX_URI_ANNOTATIONS:
        _fail("PDF_TOO_MANY_ANNOTATIONS", 413, "PDF URI 注释超出预算")

    if flexible:
        rows = []
        try:
            import pdfplumber
            with pdfplumber.open(io.BytesIO(data)) as document:
                for page in document.pages:
                    for table in page.extract_tables():
                        for row in table:
                            rows.append([str(cell or "") for cell in row])
                            _check_flexible_rows(rows)
        except PdfFailure:
            raise
        except Exception:
            rows = []
        if rows:
            return {"ok": True, "rows": rows}

    chunks: list[str] = []
    for page in pages:
        try:
            chunks.append(page.extract_text() or "")
        except Exception as exc:  # pragma: no cover - 依赖第三方异常类型
            raise PdfFailure("PDF_INVALID", 400, "PDF 文字无法提取") from exc
    text = "\n".join(chunks)
    if len(text) > MAX_EXTRACTED_CHARS:
        _fail("PDF_TEXT_TOO_LONG", 413, "PDF 提取文字超出预算")
    non_whitespace = sum(1 for char in text if not char.isspace())
    if non_whitespace < MIN_NON_WHITESPACE_CHARS:
        _fail("INSUFFICIENT_EXTRACTABLE_TEXT", 422, "PDF 可提取文字不足")
    if flexible:
        rows = [re.split(r"\t| {2,}", line.strip()) for line in text.splitlines() if line.strip()]
        _check_flexible_rows(rows)
        return {"ok": True, "rows": rows}
    return {"ok": True, "text": text}


def _check_flexible_rows(rows):
    if len(rows) > 5000 or any(len(row) > 64 for row in rows) or sum(map(len, rows)) > 50000:
        _fail("PDF_TABLE_BUDGET_EXCEEDED", 413, "PDF 表格行列超出预算")
    if any(len(cell) > 1000 for row in rows for cell in row):
        _fail("PDF_TABLE_BUDGET_EXCEEDED", 413, "PDF 单元格超出预算")


def worker_main() -> None:
    data = sys.stdin.buffer.read()
    try:
        payload = parse_pdf_bytes(data, flexible=os.environ.get("ACADEMIC_PDF_FLEXIBLE") == "1")
    except PdfFailure as exc:
        payload = {"ok": False, "code": exc.code, "status": exc.status, "message": exc.message}
    except BaseException:  # noqa: BLE001 - worker 不允许把堆栈写回父进程
        payload = {"ok": False, "code": "PDF_INVALID", "status": 400, "message": "PDF 解析失败"}
    sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    sys.stdout.buffer.flush()


def _worker_command() -> list[str]:
    backend = Path(__file__).resolve().parents[2]
    code = (
        "import sys; "
        f"sys.path.insert(0, {str(backend)!r}); "
        "from app.academics.pdf_worker import worker_main; worker_main()"
    )
    return [sys.executable, "-c", code]


def _worker_env() -> dict[str, str]:
    # 最小白名单环境：不向 worker 传递数据库/模型/凭据类配置。
    keep = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT")
    env = {name: os.environ[name] for name in keep if name in os.environ}
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run_pdf_worker(data: bytes, *, timeout: float = PDF_PARSE_TIMEOUT_SECONDS, flexible: bool = False):
    command = _worker_command()
    env = _worker_env()
    if flexible:
        env["ACADEMIC_PDF_FLEXIBLE"] = "1"
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(Path(__file__).resolve().parents[2]),
        env=env,
    )
    try:
        stdout, _stderr = process.communicate(data, timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise AppError("PDF_PARSE_TIMEOUT", "PDF 解析超过 3 秒硬期限", 408) from None
    if process.returncode != 0:
        raise AppError("PDF_PARSE_FAILED", "PDF worker 异常退出", 500)
    try:
        payload = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppError("PDF_PARSE_FAILED", "PDF worker 输出不合法", 500) from exc
    if not payload.get("ok"):
        raise AppError(
            str(payload.get("code") or "PDF_INVALID"),
            str(payload.get("message") or "PDF 解析失败"),
            int(payload.get("status") or 400),
        )
    if flexible:
        rows = payload.get("rows")
        if not isinstance(rows, list) or any(not isinstance(row, list) or any(not isinstance(c, str) for c in row) for row in rows):
            raise AppError("PDF_PARSE_FAILED", "PDF worker 表格输出不合法", 500)
        return rows
    return str(payload.get("text") or "")


class PdfWorkerPool:
    """全局 2 个 worker、单用户排队 4；额度满时 429，不等同于并行跑测试。"""

    def __init__(self, max_parallel: int = 2, per_user: int = 4) -> None:
        self._global = threading.BoundedSemaphore(max_parallel)
        self._lock = threading.Lock()
        self._pending: dict[int, int] = {}
        self._per_user = per_user
        self._max_parallel = max_parallel

    @contextmanager
    def slot(self, user_id: int) -> Iterator[None]:
        with self._lock:
            pending = self._pending.get(user_id, 0)
            if pending >= self._per_user:
                raise AppError("TOO_MANY_PARSES", "PDF 解析排队已满，请稍后重试", 429)
            self._pending[user_id] = pending + 1
        acquired = False
        try:
            acquired = self._global.acquire(timeout=PDF_PARSE_TIMEOUT_SECONDS + 2.0)
            if not acquired:
                raise AppError("TOO_MANY_PARSES", "PDF 解析排队已满，请稍后重试", 429)
            yield
        finally:
            if acquired:
                self._global.release()
            with self._lock:
                left = self._pending.get(user_id, 1) - 1
                if left <= 0:
                    self._pending.pop(user_id, None)
                else:
                    self._pending[user_id] = left

    @property
    def max_parallel(self) -> int:
        return self._max_parallel


PDF_POOL = PdfWorkerPool()
