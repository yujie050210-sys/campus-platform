"""B08-B1 学业导入 HTTP 接口。

preview 支持 ``application/json``（粘贴文本 / canonical JSON）与
``multipart/form-data``（meta + file），其余 Content-Type 一律 415；上传路径直接读
``request.stream()``，不使用 Starlette ``UploadFile``，避免 >1 MiB 落临时盘。
commit 只接受 JSON 元数据，携带 records/文件字节一律 422 COMMIT_PAYLOAD_FORBIDDEN。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.academics import adapters, flexible_adapters, grades, schemas, service
from app.academics.pdf_worker import PDF_POOL, run_pdf_worker
from app.auth.service import Actor, require_actor, require_student
from app.core.db import get_db
from app.core.errors import AppError
from app.core.upload_guard import (
    MAX_TEXT_BYTES,
    decode_text,
    guard_file_signature,
    guard_pdf_signature,
    guard_text,
    guard_text_bytes,
    guard_xlsx,
    read_json_body,
    read_multipart,
)

router = APIRouter(tags=["academics"])


@router.get("/academics/calendar/current")
def current_calendar(term: str | None = Query(None, max_length=32),
                     actor: Actor = Depends(require_actor), db: Session = Depends(get_db)):
    return service.read_current_calendar(actor, db, term)


def _content_type(request: Request) -> str:
    return request.headers.get("content-type", "").partition(";")[0].strip().lower()


def _parse_meta(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise AppError("INVALID_JSON", "meta 不是合法 JSON", 400) from exc


def _json_preview_records(envelope: dict[str, Any]) -> tuple[list[tuple[dict[str, Any], str]], list[str]]:
    source_format = envelope["source_format"]
    records = envelope["records"]
    raw_text = envelope["raw_text"]
    if envelope["source_profile"] == schemas.FLEXIBLE_SOURCE_PROFILE and source_format != "json":
        if records is not None or raw_text is None:
            raise AppError("FILE_REQUIRED", "请提供文本或上传文件", 422)
        if source_format == "html":
            return flexible_adapters.parse_html(raw_text.encode("utf-8"), envelope)
        if source_format in {"csv", "tsv"}:
            return flexible_adapters.parse_text(raw_text, envelope)
        raise AppError("FILE_REQUIRED", "该格式必须上传文件", 422)
    if records is not None and raw_text is not None:
        raise AppError("AMBIGUOUS_INPUT", "records 与 raw_text 不能同时提供", 422)
    if source_format == "json":
        if raw_text is not None:
            raise AppError("INPUT_FORMAT_MISMATCH", "JSON 格式请使用 canonical records", 422)
        if records is None:
            raise AppError("MISSING_FIELD", "缺少 records", 422)
        return adapters.records_from_json(records)
    if raw_text is not None and source_format not in {"csv", "tsv"}:
        raise AppError("INPUT_FORMAT_MISMATCH", "该 source_format 不接受 raw_text", 422)
    if source_format in {"csv", "tsv"}:
        if records is not None:
            raise AppError("INPUT_FORMAT_MISMATCH", "CSV/TSV 请使用 raw_text", 422)
        if raw_text is None:
            raise AppError("MISSING_FIELD", "缺少 raw_text", 422)
        if len(raw_text.encode("utf-8")) > MAX_TEXT_BYTES:
            raise AppError("TEXT_TOO_LARGE", "粘贴文本超过 512 KiB 上限", 413)
        guard_text(raw_text)
        if envelope["layout"] == "grid":
            return adapters.parse_grid_delimited(
                raw_text, term=envelope["term"],
                delimiter="," if source_format == "csv" else "\t",
            )
        return adapters.parse_delimited(
            raw_text,
            kind=envelope["kind"],
            term=envelope["term"],
            delimiter="," if source_format == "csv" else "\t",
        )
    if records is not None:
        raise AppError("FILE_REQUIRED", "XLSX/PDF 必须通过 multipart 文件上传", 422)
    raise AppError("FILE_REQUIRED", "XLSX/PDF 必须通过 multipart 文件上传", 422)


def _json_file_records(
    envelope: dict[str, Any], data: bytes
) -> tuple[list[tuple[dict[str, Any], str]], list[str]]:
    text = guard_text_bytes(data)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AppError("INVALID_JSON", "JSON 文件不是合法 JSON", 400) from exc
    schemas.assert_identity_free(payload)
    if isinstance(payload, dict):
        unknown = sorted(set(payload) - {"records"})
        if unknown:
            schemas.reject_unknown_fields(payload, frozenset({"records"}))
        records = payload.get("records")
    elif isinstance(payload, list):
        records = payload
    else:
        raise AppError("TYPE_MISMATCH", "JSON 文件必须是记录数组或 {records: []}", 422)
    if not isinstance(records, list):
        raise AppError("TYPE_MISMATCH", "records 必须是数组", 422)
    precheck = dict(envelope)
    precheck["records"] = records
    precheck["raw_text"] = None
    schemas.precheck_preview(precheck)
    return adapters.records_from_json(records)


def _file_preview_records(
    envelope: dict[str, Any], data: bytes, user_id: int
) -> tuple[list[tuple[dict[str, Any], str]], list[str]]:
    source_format = envelope["source_format"]
    if source_format == "pdf" and envelope["kind"] != "grades":
        raise AppError("INVALID_LAYOUT", "暂不支持课表 PDF，请改用课表模板或粘贴表格。", 422)
    if envelope["source_profile"] == schemas.FLEXIBLE_SOURCE_PROFILE:
        guard_file_signature(source_format, data)
        if source_format == "xlsx":
            guard_xlsx(data, allow_harmless_office_parts=True)
            return flexible_adapters.parse_xlsx(data, envelope)
        if source_format == "html":
            return flexible_adapters.parse_html(data, envelope)
        if source_format in {"csv", "tsv"}:
            return flexible_adapters.parse_text(decode_text(data), envelope)
        if source_format == "pdf":
            guard_pdf_signature(data)
            with PDF_POOL.slot(user_id):
                rows = run_pdf_worker(data, flexible=True)
            return flexible_adapters.consume(rows, envelope, "pdf")
    if source_format == "xlsx":
        guard_file_signature(source_format, data)
        guard_xlsx(data)
        if envelope["layout"] == "grid":
            return adapters.parse_grid_xlsx(data, term=envelope["term"])
        return adapters.parse_xlsx(data, kind=envelope["kind"], term=envelope["term"])
    if source_format == "pdf":
        guard_pdf_signature(data)
        with PDF_POOL.slot(user_id):
            text = run_pdf_worker(data)
        return adapters.parse_pdf_text(text, term=envelope["term"])
    if source_format in {"csv", "tsv"}:
        text = guard_text_bytes(data)
        if envelope["layout"] == "grid":
            return adapters.parse_grid_delimited(
                text, term=envelope["term"],
                delimiter="," if source_format == "csv" else "\t",
            )
        return adapters.parse_delimited(
            text,
            kind=envelope["kind"],
            term=envelope["term"],
            delimiter="," if source_format == "csv" else "\t",
        )
    if source_format == "json":
        return _json_file_records(envelope, data)
    raise AppError("VALIDATION_ERROR", "source_format 不受支持", 422)


@router.post("/academics/imports")
async def preview_import(
    request: Request,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    media = _content_type(request)
    if media == "application/json":
        body = await read_json_body(request)
        schemas.precheck_preview(body)
        envelope = schemas.validate_preview_envelope(body)
        try:
            raw_records, warnings = _json_preview_records(envelope)
        except flexible_adapters.NeedsMapping as result:
            return result.response
        source_file_sha256 = None
        source_file_name = None
    elif media == "multipart/form-data":
        upload = await read_multipart(request)
        meta = _parse_meta(upload.meta)
        schemas.precheck_preview(meta)
        envelope = schemas.validate_preview_envelope(meta)
        if envelope["records"] is not None or envelope["raw_text"] is not None:
            raise AppError(
                "UNKNOWN_FIELD",
                "multipart meta 不允许携带 records/raw_text",
                422,
            )
        try:
            raw_records, warnings = _file_preview_records(envelope, upload.file, actor.user_id)
        except flexible_adapters.NeedsMapping as result:
            return result.response
        source_file_sha256 = hashlib.sha256(upload.file).hexdigest()
        source_file_name = upload.filename.replace("\\", "/").rsplit("/", 1)[-1].strip()[:255] or None
    else:
        raise AppError(
            "UNSUPPORTED_CONTENT_TYPE",
            "仅接受 application/json 或 multipart/form-data",
            415,
        )
    try:
        result = service.create_preview(
            actor, db, envelope=envelope, raw_records=raw_records, warnings=warnings,
            source_file_sha256=source_file_sha256, source_file_name=source_file_name,
        )
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return result


@router.get("/academics/templates/{kind}")
def download_template(kind: str, actor: Actor = Depends(require_student)):
    return Response(flexible_adapters.template_bytes(kind),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{kind}-template.xlsx"'})


@router.get("/academics/grades")
def read_grades(
    request: Request,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    terms = request.query_params.getlist("term")
    if len(terms) > 1:
        raise AppError("VALIDATION_ERROR", "term 只能提供一次", 422)
    return grades.read_grades(actor, db, terms[0] if terms else None)


@router.get("/academics/graduation")
def read_graduation(
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    return grades.read_graduation(actor, db)


@router.get("/academics/timetable")
def read_timetable(
    term: str | None = None,
    campus: list[str] | None = Query(default=None),
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    if not isinstance(term, str) or not term.strip() or len(term.strip()) > 32:
        raise AppError("VALIDATION_ERROR", "term 必须是 1–32 字符的学期", 422)
    if campus is not None and (
        len(campus) != 1 or not campus[0].strip() or len(campus[0].strip()) > 64
    ):
        raise AppError("VALIDATION_ERROR", "campus 必须是单个 1–64 字符的校区", 422)
    selected_campus = campus[0].strip() if campus else None
    return service.read_timetable(actor, db, term.strip(), selected_campus)


@router.post("/academics/imports/{batch_id}/commit")
async def commit_import(
    batch_id: int,
    request: Request,
    actor: Actor = Depends(require_student),
    db: Session = Depends(get_db),
):
    if _content_type(request) != "application/json":
        raise AppError(
            "UNSUPPORTED_CONTENT_TYPE",
            "commit 仅接受 application/json",
            415,
        )
    body = await read_json_body(request)
    schemas.precheck_commit(body)
    normalized = schemas.normalize_commit_body(body)
    try:
        result = service.commit_import(actor, db, batch_id, normalized)
        db.commit()
    except OperationalError as exc:
        db.rollback()
        if not service.is_lock_error(exc):
            raise
        # 最终 COMMIT 也可能被 SQLite 以 BUSY/LOCKED 拒绝；此时 service 已返回，
        # 必须在本层完成与 claim 后锁错误相同的回滚、重读与 409 分类。
        service.resolve_commit_lock(
            actor, db, batch_id, normalized["expected_revision"]
        )
        raise  # pragma: no cover - resolve_commit_lock 必定抛出
    except BaseException:
        db.rollback()
        raise
    return result
