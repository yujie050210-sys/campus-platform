"""B08-B1 上传守卫：真内存读取 + OOXML/PDF 容器准入。

本模块只做输入字节与容器结构判定，**不写临时文件、不启动应用、不读业务库**：

* ``read_json_body`` / ``read_multipart`` 直接消费 ``request.stream()``，边读边计数，
  超过 10 MiB 文件 / 512 KiB 文本硬上限立即 413，不依赖 ``Content-Length``；
* ``guard_xlsx`` 在解压前用 expat 回调拒绝 DTD/ENTITY，按 ZIP 预算、闭合部件路径、
  全等 ContentType 与 RelType→目标→ContentType 三元匹配做准入；
* ``guard_pdf`` 只校验 ``%PDF-`` 签名；PDF 对象级预算在可终止子进程 worker 中执行。

错误一律抛 ``AppError``（code/status 与冻结单一致），不返回堆栈或正文。
"""
from __future__ import annotations

import io
import json
import posixpath
import re
import zipfile
import zlib
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from xml.parsers import expat

from fastapi import Request

from app.core.errors import AppError

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TEXT_BYTES = 512 * 1024
_MULTIPART_OVERHEAD = 256 * 1024
_MAX_MULTIPART_PARTS = 8

_XLSX_MAX_MEMBERS = 128
_XLSX_MAX_MEMBER_BYTES = 16 * 1024 * 1024
_XLSX_MAX_TOTAL_BYTES = 32 * 1024 * 1024
_XLSX_MAX_RATIO = 100

_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

CT_WORKBOOK = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
CT_WORKSHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
CT_STYLES = "application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"
CT_SHARED = "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"
CT_THEME = "application/vnd.openxmlformats-officedocument.theme+xml"
CT_CALC = "application/vnd.openxmlformats-officedocument.spreadsheetml.calcChain+xml"
CT_CORE = "application/vnd.openxmlformats-package.core-properties+xml"
CT_APP = "application/vnd.openxmlformats-officedocument.extended-properties+xml"
CT_CUSTOM = "application/vnd.openxmlformats-officedocument.custom-properties+xml"
CT_RELS = "application/vnd.openxmlformats-package.relationships+xml"
CT_XML = "application/xml"

REL_OFFICE_DOCUMENT = f"{_R}/officeDocument"
REL_CORE = f"{_PKG_REL_NS}/metadata/core-properties"
REL_APP = f"{_R}/extended-properties"
REL_CUSTOM = f"{_R}/custom-properties"
REL_WORKSHEET = f"{_R}/worksheet"
REL_STYLES = f"{_R}/styles"
REL_SHARED = f"{_R}/sharedStrings"
REL_THEME = f"{_R}/theme"
REL_CALC = f"{_R}/calcChain"

_ALLOWED_PART_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        r"^\[Content_Types\]\.xml$",
        r"^_rels/\.rels$",
        r"^docProps/(app|core|custom)\.xml$",
        r"^xl/workbook\.xml$",
        r"^xl/_rels/workbook\.xml\.rels$",
        r"^xl/styles\.xml$",
        r"^xl/sharedStrings\.xml$",
        r"^xl/theme/theme[1-9][0-9]*\.xml$",
        r"^xl/worksheets/sheet[1-9][0-9]*\.xml$",
        r"^xl/worksheets/_rels/sheet[1-9][0-9]*\.xml\.rels$",
        r"^xl/calcChain\.xml$",
    )
)
_SHEET_RE = re.compile(r"^xl/worksheets/sheet[1-9][0-9]*\.xml$")
_THEME_RE = re.compile(r"^xl/theme/theme[1-9][0-9]*\.xml$")
_SHEET_RELS_RE = re.compile(r"^xl/worksheets/_rels/sheet[1-9][0-9]*\.xml\.rels$")
_RELS_RE = re.compile(r"^_rels/\.rels$|^xl/_rels/workbook\.xml\.rels$")

_UNSUPPORTED_PREFIXES = (
    "xl/tables/",
    "xl/drawings/",
    "xl/charts/",
    "xl/media/",
    "xl/printersettings/",
    "xl/pivottables/",
    "xl/pivotcache/",
    "customxml/",
    "xl/embeddings/",
)

_HTML_START_RE = re.compile(
    r"(?is)^\s*(?:<!doctype\s+html\b|<html\b|<head\b|<body\b|<div\b|<p\b|<script\b|<table\b|<!--)"
)

_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_UTF32_BOMS = (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")


class _DtdForbidden(Exception):
    pass


# ---------------------------------------------------------------------------
# 请求体读取：真内存，边读边计数
# ---------------------------------------------------------------------------
async def read_json_body(request: Request, *, limit: int = MAX_TEXT_BYTES) -> Any:
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > limit:
            raise AppError("TEXT_TOO_LARGE", "请求文本超过 512 KiB 上限", 413)
    if not data:
        raise AppError("INVALID_JSON", "请求体为空或不是合法 JSON", 400)
    try:
        return json.loads(bytes(data).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppError("INVALID_JSON", "请求体不是合法 JSON", 400) from exc


@dataclass(frozen=True)
class MultipartUpload:
    meta: str
    filename: str
    file: bytes


def _header_params(value: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for part in value.split(";")[1:]:
        key, sep, raw = part.partition("=")
        if not sep:
            continue
        key = key.strip().lower()
        raw = raw.strip()
        if len(raw) >= 2 and raw[0] == raw[-1] == '"':
            raw = raw[1:-1].replace('\\"', '"')
        params[key] = raw
    return params


def _parse_multipart(body: bytes, boundary: str) -> list[tuple[str, str, bytes]]:
    try:
        delimiter = b"--" + boundary.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise AppError("MALFORMED_MULTIPART", "multipart 边界不合法", 400) from exc
    start = body.find(delimiter)
    if start < 0:
        raise AppError("MALFORMED_MULTIPART", "multipart 边界缺失", 400)
    pos = start + len(delimiter)
    parts: list[tuple[str, str, bytes]] = []
    while True:
        if body[pos : pos + 2] == b"--":
            break
        if body[pos : pos + 2] != b"\r\n":
            raise AppError("MALFORMED_MULTIPART", "multipart 分段格式不合法", 400)
        pos += 2
        header_end = body.find(b"\r\n\r\n", pos)
        if header_end < 0:
            raise AppError("MALFORMED_MULTIPART", "multipart 头缺失", 400)
        header_blob = body[pos:header_end].decode("latin-1")
        content_start = header_end + 4
        next_marker = body.find(b"\r\n" + delimiter, content_start)
        if next_marker < 0:
            raise AppError("MALFORMED_MULTIPART", "multipart 结束边界缺失", 400)
        content = body[content_start:next_marker]
        pos = next_marker + 2 + len(delimiter)

        name = ""
        filename = ""
        for line in header_blob.split("\r\n"):
            header, sep, raw = line.partition(":")
            if not sep:
                continue
            if header.strip().lower() == "content-disposition":
                params = _header_params(raw)
                name = params.get("name", "")
                filename = params.get("filename", "")
        if not name:
            raise AppError("MALFORMED_MULTIPART", "multipart 分段缺少 name", 400)
        parts.append((name, filename, content))
        if len(parts) > _MAX_MULTIPART_PARTS:
            raise AppError("MALFORMED_MULTIPART", "multipart 分段过多", 400)
    return parts


async def read_multipart(request: Request, *, meta_limit: int = MAX_TEXT_BYTES) -> MultipartUpload:
    content_type = request.headers.get("content-type", "")
    media_type, _, raw_params = content_type.partition(";")
    if media_type.strip().lower() != "multipart/form-data":
        raise AppError("UNSUPPORTED_CONTENT_TYPE", "仅接受 application/json 或 multipart/form-data", 415)
    params = _header_params(content_type)
    boundary = params.get("boundary", "")
    if not boundary:
        raise AppError("MALFORMED_MULTIPART", "multipart 缺少 boundary", 400)

    cap = MAX_FILE_BYTES + meta_limit + _MULTIPART_OVERHEAD
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > cap:
            raise AppError("FILE_TOO_LARGE", "上传文件超过 10 MiB 上限", 413)

    parsed = _parse_multipart(bytes(body), boundary)
    by_name: dict[str, tuple[str, bytes]] = {}
    for name, filename, content in parsed:
        if name not in {"meta", "file"}:
            raise AppError("UNKNOWN_FIELD", "未知表单字段", 422, {"fields": [name]})
        if name in by_name:
            raise AppError("MALFORMED_MULTIPART", "表单字段重复", 400)
        by_name[name] = (filename, content)
    if "meta" not in by_name:
        raise AppError("MISSING_FIELD", "缺少 meta 字段", 422)
    if "file" not in by_name:
        raise AppError("MISSING_FIELD", "缺少 file 字段", 422)
    meta_bytes = by_name["meta"][1]
    file_filename, file_bytes = by_name["file"]
    if len(meta_bytes) > meta_limit:
        raise AppError("TEXT_TOO_LARGE", "meta 文本超过 512 KiB 上限", 413)
    if not file_bytes:
        raise AppError("INVALID_FILE_SIGNATURE", "上传文件为空", 400)
    if len(file_bytes) > MAX_FILE_BYTES:
        raise AppError("FILE_TOO_LARGE", "上传文件超过 10 MiB 上限", 413)
    try:
        meta = meta_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AppError("INVALID_TEXT_ENCODING", "meta 不是合法 UTF-8", 400) from exc
    return MultipartUpload(meta=meta, filename=file_filename, file=file_bytes)


# ---------------------------------------------------------------------------
# Layer 1：解码 / 签名
# ---------------------------------------------------------------------------
def decode_text(data: bytes) -> str:
    if data.startswith(_UTF32_BOMS):
        raise AppError("INVALID_TEXT_ENCODING", "不支持 UTF-32 文本", 400)
    if data.startswith(b"\x2b\x2f\x76"):
        raise AppError("INVALID_TEXT_ENCODING", "不支持 UTF-7 文本", 400)
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise AppError("INVALID_TEXT_ENCODING", "文本不是合法 UTF-8", 400) from exc
    elif data.startswith(_UTF16_BOMS):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise AppError("INVALID_TEXT_ENCODING", "文本不是合法 UTF-16", 400) from exc
    else:
        if b"\x00" in data:
            raise AppError("BINARY_OR_NULL_BYTES_FORBIDDEN", "文本含 NUL 字节", 400)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            try:
                text = data.decode("gb18030")
            except UnicodeDecodeError as exc:
                raise AppError("INVALID_TEXT_ENCODING", "文本既不是 UTF-8 也不是 GB18030", 400) from exc
    if "\x00" in text:
        raise AppError("BINARY_OR_NULL_BYTES_FORBIDDEN", "文本含 NUL 字符", 400)
    return text


def guard_text(text: str) -> None:
    if _HTML_START_RE.match(text):
        raise AppError("HTML_CONTENT_FORBIDDEN", "不支持 HTML 内容，请上传纯文本或表格文件", 400)


def guard_text_bytes(data: bytes) -> str:
    text = decode_text(data)
    guard_text(text)
    return text


def guard_file_signature(source_format: str, data: bytes) -> None:
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        raise AppError("LEGACY_XLS_UNSUPPORTED", "不支持旧版 XLS，请另存为 XLSX", 400)
    if source_format == "xlsx" and not data.startswith(b"PK\x03\x04"):
        raise AppError("INVALID_FILE_SIGNATURE", "XLSX 文件签名不合法", 400)
    if source_format == "pdf" and not data.startswith(b"%PDF-"):
        raise AppError("INVALID_FILE_SIGNATURE", "PDF 文件签名不合法", 400)


# ---------------------------------------------------------------------------
# Layer 2：XLSX 容器
# ---------------------------------------------------------------------------
def _reject_dtd(data: bytes) -> None:
    parser = expat.ParserCreate()

    def start_doctype(*_args: Any) -> None:
        raise _DtdForbidden()

    def entity_decl(*_args: Any) -> None:
        raise _DtdForbidden()

    parser.StartDoctypeDeclHandler = start_doctype
    parser.EntityDeclHandler = entity_decl
    parser.ExternalEntityRefHandler = lambda *_args: 0
    try:
        parser.Parse(data, True)
    except _DtdForbidden as exc:
        raise AppError("XML_DTD_FORBIDDEN", "XML 中不允许 DTD/ENTITY", 400) from exc
    except expat.ExpatError as exc:
        raise AppError("XLSX_INVALID_XML", "XLSX XML 部件不合法", 400) from exc


def _xml_root(data: bytes) -> ET.Element:
    _reject_dtd(data)
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise AppError("XLSX_INVALID_XML", "XLSX XML 部件不合法", 400) from exc


def _is_unsupported_part(name: str) -> bool:
    lower = name.casefold()
    if lower == "xl/vbaproject.bin" or lower.endswith("/vbaproject.bin"):
        return True
    return any(lower.startswith(prefix) for prefix in _UNSUPPORTED_PREFIXES)


def _part_content_types(parts: dict[str, bytes]) -> tuple[dict[str, str], dict[str, str]]:
    raw = parts.get("[Content_Types].xml")
    if raw is None:
        raise AppError("XLSX_FORBIDDEN_PART", "XLSX 缺少 [Content_Types].xml", 400)
    root = _xml_root(raw)
    if root.tag != f"{{{_CT_NS}}}Types":
        raise AppError("XLSX_FORBIDDEN_PART", "Content Types 命名空间不合法", 400)
    defaults: dict[str, str] = {}
    overrides: dict[str, str] = {}
    for child in root:
        if child.tag == f"{{{_CT_NS}}}Default":
            extension = (child.get("Extension") or "").casefold()
            content_type = child.get("ContentType") or ""
            if not extension or not content_type:
                raise AppError("XLSX_FORBIDDEN_PART", "Content Types 条目不完整", 400)
            defaults[extension] = content_type
        elif child.tag == f"{{{_CT_NS}}}Override":
            part_name = child.get("PartName") or ""
            content_type = child.get("ContentType") or ""
            if not part_name.startswith("/") or not content_type:
                raise AppError("XLSX_FORBIDDEN_PART", "Content Types Override 不完整", 400)
            overrides[part_name[1:]] = content_type
        else:
            raise AppError("XLSX_FORBIDDEN_PART", "Content Types 含未知条目", 400)
    return defaults, overrides


def _content_type_for(name: str, defaults: dict[str, str], overrides: dict[str, str]) -> str | None:
    if name in overrides:
        return overrides[name]
    _, dot, extension = name.rpartition(".")
    if not dot:
        return None
    return defaults.get(extension.casefold())


def _resolve_target(source_part: str | None, target: str) -> str:
    if not target:
        raise AppError("XLSX_FORBIDDEN_PART", "关系目标为空", 400)
    lowered = target.casefold()
    if lowered.startswith(("http:", "https:", "ftp:", "file:", "mailto:")) or target.startswith("\\\\"):
        raise AppError("XLSX_EXTERNAL_LINK_FORBIDDEN", "XLSX 不允许外部链接", 400)
    decoded = unquote(target)
    lowered = decoded.casefold()
    if lowered.startswith(("http:", "https:", "ftp:", "file:", "mailto:")) or decoded.startswith("\\\\"):
        raise AppError("XLSX_EXTERNAL_LINK_FORBIDDEN", "XLSX 不允许外部链接", 400)
    if "\\" in decoded:
        raise AppError("XLSX_FORBIDDEN_PART", "关系目标含反斜线", 400)
    if decoded.startswith("//"):
        raise AppError("XLSX_EXTERNAL_LINK_FORBIDDEN", "关系目标带 authority", 400)
    if decoded.startswith("/"):
        resolved = decoded[1:]
    else:
        base = posixpath.dirname(source_part) if source_part else ""
        resolved = posixpath.join(base, decoded)
    resolved = posixpath.normpath(resolved)
    if resolved in {".", ".."} or resolved.startswith("../") or resolved.startswith("/"):
        raise AppError("XLSX_FORBIDDEN_PART", "关系目标越出包根", 400)
    return resolved


def _relationships(data: bytes) -> list[tuple[str, str, str]]:
    root = _xml_root(data)
    if root.tag != f"{{{_PKG_REL_NS}}}Relationships":
        raise AppError("XLSX_FORBIDDEN_PART", "关系部件命名空间不合法", 400)
    relations: list[tuple[str, str, str]] = []
    for child in root:
        if child.tag != f"{{{_PKG_REL_NS}}}Relationship":
            raise AppError("XLSX_FORBIDDEN_PART", "关系部件含未知元素", 400)
        rel_type = child.get("Type") or ""
        target = child.get("Target") or ""
        mode = (child.get("TargetMode") or "").casefold()
        if mode == "external":
            raise AppError("XLSX_EXTERNAL_LINK_FORBIDDEN", "XLSX 不允许外部链接", 400)
        relations.append((rel_type, target, mode))
    return relations


def _match_triplet(
    source_part: str | None,
    rel_type: str,
    target: str,
    parts: dict[str, bytes],
    defaults: dict[str, str],
    overrides: dict[str, str],
    reachable: set[str],
) -> None:
    if source_part is None:
        allowed: dict[str, tuple[str | re.Pattern[str], str]] = {
            REL_OFFICE_DOCUMENT: ("xl/workbook.xml", CT_WORKBOOK),
            REL_CORE: ("docProps/core.xml", CT_CORE),
            REL_APP: ("docProps/app.xml", CT_APP),
            REL_CUSTOM: ("docProps/custom.xml", CT_CUSTOM),
        }
    else:
        allowed = {
            REL_WORKSHEET: (_SHEET_RE, CT_WORKSHEET),
            REL_STYLES: ("xl/styles.xml", CT_STYLES),
            REL_SHARED: ("xl/sharedStrings.xml", CT_SHARED),
            REL_THEME: (_THEME_RE, CT_THEME),
            REL_CALC: ("xl/calcChain.xml", CT_CALC),
        }
    rule = allowed.get(rel_type)
    if rule is None:
        raise AppError("XLSX_FORBIDDEN_PART", "XLSX 关系类型不在白名单", 400)
    resolved = _resolve_target(source_part, target)
    expected_target, expected_type = rule
    if isinstance(expected_target, re.Pattern):
        target_ok = expected_target.fullmatch(resolved) is not None
    else:
        target_ok = resolved == expected_target
    if not target_ok:
        raise AppError("XLSX_FORBIDDEN_PART", "XLSX 关系目标不在白名单", 400)
    if resolved not in parts:
        raise AppError("XLSX_FORBIDDEN_PART", "XLSX 关系目标部件不存在", 400)
    if _content_type_for(resolved, defaults, overrides) != expected_type:
        raise AppError("XLSX_FORBIDDEN_PART", "XLSX 部件 ContentType 不匹配", 400)
    reachable.add(resolved)


_HARMLESS_RULES = (
    (re.compile(r"^xl/printerSettings/printerSettings[1-9][0-9]*\.bin$"), f"{_R}/printerSettings",
     {"application/vnd.openxmlformats-officedocument.spreadsheetml.printerSettings", "application/octet-stream"}),
    (re.compile(r"^xl/comments[1-9][0-9]*\.xml$"), f"{_R}/comments",
     {"application/vnd.openxmlformats-officedocument.spreadsheetml.comments+xml"}),
    (re.compile(r"^xl/drawings/vmlDrawing[1-9][0-9]*\.vml$"), f"{_R}/vmlDrawing",
     {"application/vnd.openxmlformats-officedocument.vmlDrawing"}),
    (re.compile(r"^xl/metadata\.xml$"), f"{_R}/sheetMetadata",
     {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheetMetadata+xml"}),
    (re.compile(r"^docProps/thumbnail\.(wmf|emf|jpeg|jpg|png)$"), f"{_PKG_REL_NS}/metadata/thumbnail",
     {"image/x-wmf", "image/x-emf", "image/jpeg", "image/png"}),
)


def _harmless_rule(name: str):
    return next((rule for rule in _HARMLESS_RULES if rule[0].fullmatch(name)), None)


def _harmless_relation(source, rel_type, target, mode, parts, defaults, overrides, reachable):
    if mode not in {"", "internal"}:
        raise AppError("XLSX_FORBIDDEN_PART", "关系 TargetMode 不合法", 400)
    resolved = _resolve_target(source, target)
    rule = _harmless_rule(resolved)
    if rule is None or rule[1] != rel_type or resolved not in parts or _content_type_for(resolved, defaults, overrides) not in rule[2]:
        raise AppError("XLSX_FORBIDDEN_PART", "无害部件关系三元组不匹配", 400)
    allowed = ({f"{_R}/printerSettings", f"{_R}/comments", f"{_R}/vmlDrawing"} if source and _SHEET_RE.fullmatch(source)
               else {f"{_R}/sheetMetadata"} if source == "xl/workbook.xml"
               else {f"{_PKG_REL_NS}/metadata/thumbnail"} if source is None else set())
    if rel_type not in allowed:
        raise AppError("XLSX_FORBIDDEN_PART", "无害部件关系来源不合法", 400)
    reachable.add(resolved)


def guard_xlsx(data: bytes, *, allow_harmless_office_parts: bool = False) -> None:
    if len(data) > MAX_FILE_BYTES:
        raise AppError("FILE_TOO_LARGE", "文件超过 10 MiB 上限", 413)
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        raise AppError("INVALID_XLSX_CONTAINER", "XLSX 不是合法 ZIP 容器", 400) from exc

    with archive:
        infos = archive.infolist()
        if not 1 <= len(infos) <= _XLSX_MAX_MEMBERS:
            raise AppError("XLSX_ZIP_BUDGET_EXCEEDED", "XLSX ZIP 成员数超出预算", 413)
        names: set[str] = set()
        parts: dict[str, bytes] = {}
        unsupported_parts: list[str] = []
        unknown_parts: list[str] = []
        total = 0
        for info in infos:
            name = info.filename
            if name in names:
                raise AppError("XLSX_UNSAFE_PATH", "XLSX ZIP 存在重名成员", 400)
            names.add(name)
            if (
                not name
                or name.startswith("/")
                or "\\" in name
                or name.endswith("/")
                or any(segment == ".." for segment in name.split("/"))
            ):
                raise AppError("XLSX_UNSAFE_PATH", "XLSX ZIP 成员路径不安全", 400)
            if info.flag_bits & 0x1:
                raise AppError("XLSX_ENCRYPTED_PART", "XLSX 含加密成员", 400)
            if info.file_size > _XLSX_MAX_MEMBER_BYTES:
                raise AppError("XLSX_ZIP_BUDGET_EXCEEDED", "XLSX 单成员解压超出预算", 413)
            if info.file_size > 0 and (
                info.compress_size == 0 or info.file_size > info.compress_size * _XLSX_MAX_RATIO
            ):
                raise AppError("XLSX_ZIP_BUDGET_EXCEEDED", "XLSX 压缩比超出预算", 413)
            total += info.file_size
            if total > _XLSX_MAX_TOTAL_BYTES:
                raise AppError("XLSX_ZIP_BUDGET_EXCEEDED", "XLSX 累计解压超出预算", 413)
            if not any(pattern.fullmatch(name) for pattern in _ALLOWED_PART_PATTERNS) and not (
                allow_harmless_office_parts and _harmless_rule(name)
            ):
                # 先扫完全部成员再判定：冻结 §6.2 要求已知不支持 feature 的 415
                # 优先于通用未知部件的 400，不能被 ZIP 成员顺序左右。
                if _is_unsupported_part(name):
                    unsupported_parts.append(name)
                else:
                    unknown_parts.append(name)
                continue
            try:
                with archive.open(info) as stream:
                    content = bytearray()
                    while True:
                        chunk = stream.read(64 * 1024)
                        if not chunk:
                            break
                        content.extend(chunk)
                        if len(content) > _XLSX_MAX_MEMBER_BYTES:
                            raise AppError("XLSX_ZIP_BUDGET_EXCEEDED", "XLSX 单成员解压超出预算", 413)
                        if total - info.file_size + len(content) > _XLSX_MAX_TOTAL_BYTES:
                            raise AppError("XLSX_ZIP_BUDGET_EXCEEDED", "XLSX 累计解压超出预算", 413)
            except (zipfile.BadZipFile, RuntimeError, zlib.error, EOFError) as exc:
                raise AppError("INVALID_XLSX_CONTAINER", "XLSX ZIP 成员无法解压", 400) from exc
            parts[name] = bytes(content)

    # D1：所有后由 expat/openpyxl 解析的 XML/关系成员都必须在展开前拒绝
    # DTD/ENTITY，而不是只检查 [Content_Types].xml 一个部件。该检查先于
    # 415/400 分类，确保任何会被 XML 解析器读取的成员都不能携带 DTD。
    for name, content in parts.items():
        if name.endswith(".xml") or name.endswith(".rels") or (allow_harmless_office_parts and name.endswith(".vml")):
            _reject_dtd(content)
        if allow_harmless_office_parts and name.endswith(".vml"):
            root = _xml_root(content)
            for element in root.iter():
                if element.tag.rsplit("}", 1)[-1].casefold() == "script":
                    raise AppError("XLSX_FORBIDDEN_PART", "VML 不允许主动内容", 400)
                for key, value in element.attrib.items():
                    key = key.rsplit("}", 1)[-1].casefold()
                    if (key.startswith("on") or key == "targetmode" and value.casefold() == "external"
                        or key in {"href", "src", "source", "url"} and not value.startswith("#")
                        or re.search(r"javascript:|vbscript:|(?:https?|ftp|file):|^//|^\\\\", value, re.I)):
                        raise AppError("XLSX_FORBIDDEN_PART", "VML 不允许外链或主动内容", 400)

    # 非 XLSX 包（如 DOCX 改名）没有 workbook/worksheet 骨架，先按通用未知部件
    # 400 拒绝；415 优先级只在确实是 XLSX 包时生效，避免把“根本不是表格”误报
    # 成“含不支持 feature”。
    looks_like_xlsx = "xl/workbook.xml" in names and any(
        _SHEET_RE.fullmatch(name) for name in names
    )
    if not looks_like_xlsx:
        raise AppError("XLSX_FORBIDDEN_PART", "XLSX 缺少必需部件", 400)
    if unsupported_parts:
        raise AppError(
            "XLSX_FEATURE_UNSUPPORTED",
            "该 XLSX 含本批不支持的部件；请另存为纯数据工作表或使用平台模板",
            415,
        )
    if unknown_parts:
        raise AppError(
            "XLSX_FORBIDDEN_PART", "XLSX 含未知部件", 400, {"part": unknown_parts[0]}
        )

    defaults, overrides = _part_content_types(parts)
    for name in parts:
        actual = _content_type_for(name, defaults, overrides)
        harmless = _harmless_rule(name) if allow_harmless_office_parts else None
        if harmless:
            if actual not in harmless[2]:
                raise AppError("XLSX_FORBIDDEN_PART", "无害部件 ContentType 不匹配", 400)
            if name.startswith("docProps/thumbnail."):
                extension = name.rsplit(".", 1)[1]
                expected = {"wmf": "image/x-wmf", "emf": "image/x-emf", "jpeg": "image/jpeg", "jpg": "image/jpeg", "png": "image/png"}[extension]
                if actual != expected:
                    raise AppError("XLSX_FORBIDDEN_PART", "缩略图 ContentType 不匹配", 400)
        elif name == "[Content_Types].xml":
            if actual != CT_XML:
                raise AppError("XLSX_FORBIDDEN_PART", "[Content_Types].xml ContentType 不匹配", 400)
        elif name.endswith(".rels"):
            if actual != CT_RELS:
                raise AppError("XLSX_FORBIDDEN_PART", "关系部件 ContentType 不匹配", 400)
        elif name.startswith("docProps/"):
            expected = {
                "docProps/core.xml": CT_CORE,
                "docProps/app.xml": CT_APP,
                "docProps/custom.xml": CT_CUSTOM,
            }[name]
            if actual != expected:
                raise AppError("XLSX_FORBIDDEN_PART", "docProps ContentType 不匹配", 400)
        elif name == "xl/workbook.xml":
            if actual != CT_WORKBOOK:
                raise AppError("XLSX_FORBIDDEN_PART", "workbook ContentType 不匹配", 400)
        elif _SHEET_RE.fullmatch(name):
            if actual != CT_WORKSHEET:
                raise AppError("XLSX_FORBIDDEN_PART", "worksheet ContentType 不匹配", 400)
        elif name == "xl/styles.xml":
            if actual != CT_STYLES:
                raise AppError("XLSX_FORBIDDEN_PART", "styles ContentType 不匹配", 400)
        elif name == "xl/sharedStrings.xml":
            if actual != CT_SHARED:
                raise AppError("XLSX_FORBIDDEN_PART", "sharedStrings ContentType 不匹配", 400)
        elif _THEME_RE.fullmatch(name):
            if actual != CT_THEME:
                raise AppError("XLSX_FORBIDDEN_PART", "theme ContentType 不匹配", 400)
        elif name == "xl/calcChain.xml":
            if actual != CT_CALC:
                raise AppError("XLSX_FORBIDDEN_PART", "calcChain ContentType 不匹配", 400)
        else:  # pragma: no cover - 允许集已闭合
            raise AppError("XLSX_FORBIDDEN_PART", "XLSX 含未知部件", 400)

    required = {"[Content_Types].xml", "xl/workbook.xml"}
    if not required.issubset(parts):
        raise AppError("XLSX_FORBIDDEN_PART", "XLSX 缺少必需部件", 400)
    if not any(_SHEET_RE.fullmatch(name) for name in parts):
        raise AppError("XLSX_FORBIDDEN_PART", "XLSX 缺少工作表部件", 400)

    reachable: set[str] = set()
    root_rels = parts.get("_rels/.rels")
    if root_rels is None:
        raise AppError("XLSX_FORBIDDEN_PART", "XLSX 缺少包关系部件", 400)
    for rel_type, target, _mode in _relationships(root_rels):
        if allow_harmless_office_parts and rel_type == f"{_PKG_REL_NS}/metadata/thumbnail":
            _harmless_relation(None, rel_type, target, _mode, parts, defaults, overrides, reachable)
        else:
            _match_triplet(None, rel_type, target, parts, defaults, overrides, reachable)

    workbook_rels = parts.get("xl/_rels/workbook.xml.rels")
    if workbook_rels is None:
        raise AppError("XLSX_FORBIDDEN_PART", "XLSX 缺少 workbook 关系部件", 400)
    for rel_type, target, _mode in _relationships(workbook_rels):
        if allow_harmless_office_parts and rel_type == f"{_R}/sheetMetadata":
            _harmless_relation("xl/workbook.xml", rel_type, target, _mode, parts, defaults, overrides, reachable)
        else:
            _match_triplet("xl/workbook.xml", rel_type, target, parts, defaults, overrides, reachable)

    if allow_harmless_office_parts:
        for name in parts:
            if _SHEET_RELS_RE.fullmatch(name):
                source = "xl/worksheets/" + name.rsplit("/", 1)[1][:-5]
                if source not in parts:
                    raise AppError("XLSX_FORBIDDEN_PART", "孤立 worksheet 关系", 400)
                for rel_type, target, mode in _relationships(parts[name]):
                    _harmless_relation(source, rel_type, target, mode, parts, defaults, overrides, reachable)

    for name in parts:
        if name == "[Content_Types].xml" or _RELS_RE.fullmatch(name):
            continue
        if _SHEET_RELS_RE.fullmatch(name):
            continue
        if name not in reachable:
            raise AppError("XLSX_FORBIDDEN_PART", "XLSX 含孤立部件", 400, {"part": name})

    for name in parts:
        if _SHEET_RELS_RE.fullmatch(name):
            if not allow_harmless_office_parts and _relationships(parts[name]):
                raise AppError("XLSX_FORBIDDEN_PART", "worksheet 关系本批不允许", 400)


def guard_pdf_signature(data: bytes) -> None:
    guard_file_signature("pdf", data)


# ---------------------------------------------------------------------------
# 通用资料上传：起始结构判定 + PDF/DOCX 魔数
# ---------------------------------------------------------------------------
_GENERAL_HTML_START_RE = re.compile(
    r"(?i)\A(?:<!doctype\s+html(?=\s|[/>]|\Z)"
    r"|<(?:html|head|meta|title|link|style|body|div|p|script|table)(?=\s|[/>]|\Z)"
    r"|<\?xml(?=\s|[?>]|\Z)|<!entity(?=\s|>|\Z))"
)
_PDF_MAGIC = b"%PDF-"
_DOCX_MAGIC = b"PK\x03\x04"


def guard_general_upload(suffix: str, content: bytes) -> None:
    """通用资料入口：只锚开头的结构判定与 PDF/DOCX 魔数校验。

    前导空白与紧邻的、已闭合的 ``<!-- … -->`` 由单调游标消费；每段只找第一个
    闭合符，不回退，也不在正文中搜索标签。未闭合的前导注释直接拒绝。文本分支
    只复用 ``decode_text``，不走学业专用的 ``guard_text_bytes``。
    """
    suffix = suffix.lower()
    if suffix in {".txt", ".md", ".markdown"}:
        text = decode_text(content)
        cursor = 0
        length = len(text)
        while True:
            while cursor < length and text[cursor].isspace():
                cursor += 1
            if not text.startswith("<!--", cursor):
                break
            end = text.find("-->", cursor + 4)
            if end < 0:
                raise AppError("HTML_CONTENT_FORBIDDEN", "不支持 HTML 内容，请上传纯文本或表格文件", 400)
            cursor = end + 3
        if _GENERAL_HTML_START_RE.match(text[cursor:]):
            raise AppError("HTML_CONTENT_FORBIDDEN", "不支持 HTML 内容，请上传纯文本或表格文件", 400)
        return
    if suffix == ".pdf":
        if not content.startswith(_PDF_MAGIC):
            raise AppError("INVALID_FILE_SIGNATURE", "PDF 文件签名不合法", 400)
        return
    if suffix == ".docx":
        if not content.startswith(_DOCX_MAGIC):
            raise AppError("INVALID_FILE_SIGNATURE", "DOCX 文件签名不合法", 400)
