"""B08-B1 上传守卫与解析预算验收（c1–c4）。

只使用纯合成字节：openpyxl 生成的 XLSX、手工拼装的最小 PDF、ZIP 变换样本。
不读真实 .env/业务库/学校文件，不写临时盘（守卫本身零临时文件）。
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import ExitStack, closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.academics import adapters
from app.academics.pdf_worker import (
    MAX_PDF_OBJECTS,
    PDF_PARSE_TIMEOUT_SECONDS,
    PdfFailure,
    PdfWorkerPool,
    _worker_env,
    parse_pdf_bytes,
    run_pdf_worker,
)
from app.auth.service import hash_password
from app.core import upload_guard as G
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.db.models import (
    AcademicImportAudit,
    AcademicImportBatch,
    AcademicImportRecord,
    CourseMeeting,
    GradeAttempt,
    MutationRecord,
    User,
)
from app.main import app

API = "/api/v1"
BROWSER = "http://127.0.0.1:8000"
PASSWORD = "b08-guard-password-2026"

SCHEDULE_HEADER = ["课程名称", "星期", "节次", "周次", "教师", "上课地点"]
GRADE_HEADER = ["课程名称", "成绩", "学分", "学年学期"]

TABLE_MODELS = (
    AcademicImportBatch,
    AcademicImportRecord,
    AcademicImportAudit,
    CourseMeeting,
    GradeAttempt,
    MutationRecord,
)


# ---------------------------------------------------------------------------
# 合成账号 / HTTP 工具
# ---------------------------------------------------------------------------
def _make_user(db, username: str = "b08_guard") -> User:
    user = User(
        username=username,
        password_hash=hash_password(PASSWORD),
        role="student",
        display_name=username,
        department="人工智能学院",
        grade="2023级",
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(user)
    db.commit()
    return user


def _login(client, username: str = "b08_guard") -> dict[str, str]:
    from tests.owner_support import login_headers
    return login_headers(client, username)


def _counts(db) -> dict[str, int]:
    from sqlalchemy import func, select

    return {
        model.__tablename__: int(db.scalar(select(func.count()).select_from(model)) or 0)
        for model in TABLE_MODELS
    }


def _tree(root: Path) -> list[tuple[str, int]]:
    if not root.exists():
        return []
    return sorted(
        (path.relative_to(root).as_posix(), path.stat().st_size)
        for path in root.rglob("*")
        if path.is_file()
    )


def _preview_upload(client, headers, meta: dict, data: bytes, filename: str = "sample.bin"):
    return client.post(
        f"{API}/academics/imports",
        files={
            "meta": (None, json.dumps(meta, ensure_ascii=False).encode("utf-8")),
            "file": (filename, data, "application/octet-stream"),
        },
        headers=headers,
    )


def _schedule_record(course: str = "合成课程", weekday: int = 1, section: int = 1) -> dict:
    return {
        "course_name": course,
        "teacher": "合成教师",
        "location": "A101",
        "weekday": weekday,
        "section_start": section,
        "section_end": section + 1,
        "weeks": [1, 2, 3],
        "term": "2026-2027-1",
    }


def _preview_meta(source_format: str, kind: str = "schedule", scope: str = "partial") -> dict:
    return {
        "kind": kind,
        "term": "2026-2027-1",
        "source_profile": "p1_template",
        "source_format": source_format,
        "scope": scope,
    }


# ---------------------------------------------------------------------------
# 合成 XLSX / ZIP / PDF
# ---------------------------------------------------------------------------
def _xlsx_bytes(header: list[str], rows: list[list[object]], *, sheets: int = 1) -> bytes:
    import openpyxl

    workbook = openpyxl.Workbook()
    default = workbook.active
    default.title = "Sheet1"
    default.append(header)
    for row in rows:
        default.append(row)
    for index in range(2, sheets + 1):
        sheet = workbook.create_sheet(f"Sheet{index}")
        sheet.append(header)
        sheet.append(rows[0] if rows else ["占位课程", 1, 1, "1-2", "", ""])
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


def _late_sheet_xlsx(first_row: int) -> bytes:
    """首表正常；第二表首个非空行固定在 ``first_row``，用于 5000/5001 行边界。"""
    import openpyxl

    workbook = openpyxl.Workbook()
    visible = workbook.active
    visible.title = "Sheet1"
    visible.append(["课程名称", "成绩"])
    visible.append(["Visible course", "90"])
    late = workbook.create_sheet("LateData")
    late.cell(first_row, 1, "课程名称")
    late.cell(first_row, 2, "成绩")
    late.cell(first_row + 1, 1, "Hidden course")
    late.cell(first_row + 1, 2, "80")
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    return stream.getvalue()


def _read_zip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {info.filename: archive.read(info) for info in archive.infolist()}


def _write_zip(entries: dict[str, bytes], *, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=compression) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return stream.getvalue()


def _replace_in_zip(data: bytes, replacements: list[tuple[str, bytes]]) -> bytes:
    entries = _read_zip(data)
    for name, content in replacements:
        entries[name] = content
    return _write_zip(entries)


def _sheet100(data: bytes, *, absolute_target: bool) -> bytes:
    entries = _read_zip(data)
    entries["xl/worksheets/sheet100.xml"] = entries.pop("xl/worksheets/sheet1.xml")
    entries["xl/_rels/workbook.xml.rels"] = entries["xl/_rels/workbook.xml.rels"].replace(
        b"worksheets/sheet1.xml",
        b"worksheets/sheet100.xml",
    )
    entries["[Content_Types].xml"] = entries["[Content_Types].xml"].replace(
        b"/xl/worksheets/sheet1.xml", b"/xl/worksheets/sheet100.xml"
    )
    if b"sheet1.xml" in entries.get("xl/workbook.xml", b""):
        entries["xl/workbook.xml"] = entries["xl/workbook.xml"].replace(
            b"sheet1.xml", b"sheet100.xml"
        )
    if absolute_target:
        entries["xl/_rels/workbook.xml.rels"] = entries["xl/_rels/workbook.xml.rels"].replace(
            b'"worksheets/sheet100.xml"', b'"/xl/worksheets/sheet100.xml"'
        )
    return _write_zip(entries)


def _patch_encrypted_flag(data: bytes) -> bytes:
    """把中央目录（及本地头）的通用标志位加 0x1，模拟加密成员。"""
    buffer = bytearray(data)
    index = 0
    while True:
        index = buffer.find(b"PK\x01\x02", index)
        if index < 0:
            break
        flags = int.from_bytes(buffer[index + 8 : index + 10], "little")
        buffer[index + 8 : index + 10] = (flags | 0x1).to_bytes(2, "little")
        index += 4
    index = 0
    while True:
        index = buffer.find(b"PK\x03\x04", index)
        if index < 0:
            break
        flags = int.from_bytes(buffer[index + 6 : index + 8], "little")
        buffer[index + 6 : index + 8] = (flags | 0x1).to_bytes(2, "little")
        index += 4
    return bytes(buffer)


def _docx_bytes() -> bytes:
    import docx

    document = docx.Document()
    document.add_paragraph("not a spreadsheet")
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def _pdf_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("\t", "\\t")
        .replace("\r", "")
        .replace("\n", "\\n")
    )


def _pdf(objects: dict[int, bytes], *, trailer_extra: bytes = b"") -> bytes:
    """最小合法 PDF：对象字典由调用方给出（键为对象号，值含 <<...>> 或 stream 体）。"""
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for number in sorted(objects):
        offsets[number] = len(out)
        out.extend(f"{number} 0 obj\n".encode("ascii"))
        out.extend(objects[number])
        out.extend(b"\nendobj\n")
    size = max(objects) + 1
    xref_offset = len(out)
    out.extend(f"xref\n0 {size}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for number in range(1, size):
        if number in offsets:
            out.extend(f"{offsets[number]:010d} 00000 n \n".encode("ascii"))
        else:
            out.extend(b"0000000000 00000 f \n")
    out.extend(b"trailer\n")
    out.extend(f"<< /Size {size} /Root 1 0 R ".encode("ascii"))
    out.extend(trailer_extra)
    out.extend(b" >>\n")
    out.extend(f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def _text_pdf(
    lines: list[str],
    *,
    extra_catalog: bytes = b"",
    extra_page: bytes = b"",
    extra_objects: dict[int, bytes] | None = None,
    annots: list[tuple[bytes, bytes]] | None = None,
) -> bytes:
    """生成可被 pypdf 提取文字的最小 PDF。第 1–5 号对象为固定骨架。"""
    content_lines = ["BT /F1 12 Tf 72 760 Td"]
    for index, line in enumerate(lines):
        if index:
            content_lines.append("0 -16 Td")
        content_lines.append(f"({_pdf_escape(line)}) Tj")
    content_lines.append("ET")
    content = "\n".join(content_lines).encode("latin-1")
    page_head = (
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R "
    )
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R " + extra_catalog + b" >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: page_head + extra_page + b" >>",
        4: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        5: b"<< /Length " + str(len(content)).encode("ascii") + b" >>\nstream\n" + content + b"\nendstream",
    }
    if extra_objects:
        objects.update(extra_objects)
    if annots:
        # 仅用于 URI 预算样本：把注释对象引用挂到页面 /Annots。
        refs = []
        for offset, (annot, _action) in enumerate(annots):
            number = 100 + offset * 2
            objects[number] = annot
            refs.append(f"{number} 0 R".encode("ascii"))
        objects[3] = page_head + b"/Annots [" + b" ".join(refs) + b"] " + extra_page + b" >>"
    return _pdf(objects)


def _assert_app_error(exc_info, status: int, code: str) -> None:
    assert exc_info.value.status_code == status, exc_info.value.code
    assert exc_info.value.code == code


# ---------------------------------------------------------------------------
# Layer 1：解码 / 签名 / HTML
# ---------------------------------------------------------------------------
def test_layer1_bom_decoding_accepts_utf8_and_utf16_and_rejects_utf32_utf7():
    assert G.decode_text(b"\xef\xbb\xbfCourse,Score") == "Course,Score"
    assert G.decode_text("课程,成绩".encode("utf-16")) == "课程,成绩"
    for payload in (
        b"\xff\xfe\x00\x00C\x00o\x00u\x00r\x00s\x00e\x00",
        b"\x00\x00\xfe\xff\x00C\x00o\x00u\x00r\x00s\x00e",
    ):
        with pytest.raises(AppError) as caught:
            G.decode_text(payload)
        _assert_app_error(caught, 400, "INVALID_TEXT_ENCODING")
    with pytest.raises(AppError) as caught:
        G.decode_text(b"+/v8AAA")
    _assert_app_error(caught, 400, "INVALID_TEXT_ENCODING")


def test_layer1_nul_and_encoding_fallback_and_signature_rules():
    with pytest.raises(AppError) as caught:
        G.decode_text(b"Course\x00Score")
    _assert_app_error(caught, 400, "BINARY_OR_NULL_BYTES_FORBIDDEN")
    assert G.decode_text("课程,成绩".encode("gb18030")) == "课程,成绩"
    with pytest.raises(AppError) as caught:
        G.decode_text(b"\xff\xff\xff\xff")
    _assert_app_error(caught, 400, "INVALID_TEXT_ENCODING")

    with pytest.raises(AppError) as caught:
        G.guard_file_signature("xlsx", b"\xd0\xcf\x11\xe0rest")
    _assert_app_error(caught, 400, "LEGACY_XLS_UNSUPPORTED")
    for source_format, data in (("xlsx", b"not-zip"), ("pdf", b"not-pdf")):
        with pytest.raises(AppError) as caught:
            G.guard_file_signature(source_format, data)
        _assert_app_error(caught, 400, "INVALID_FILE_SIGNATURE")


def test_layer1_html_prefix_rejected_but_text_values_are_not():
    for sample in (
        "<!DOCTYPE html><html></html>",
        "  <div>hello</div>",
        "<p>hi</p>",
        "<script>alert(1)</script>",
        "<!-- comment -->",
    ):
        with pytest.raises(AppError) as caught:
            G.guard_text(sample)
        _assert_app_error(caught, 400, "HTML_CONTENT_FORBIDDEN")
    for sample in (
        "课程名称,星期,节次,周次\n<div>,1,1-2,1-16",
        "Course Name,Score\n<html>,90",
        "a,b,c",
    ):
        G.guard_text(sample)


# ---------------------------------------------------------------------------
# c1：XLSX 守卫正例
# ---------------------------------------------------------------------------
def test_c1_openpyxl_xlsx_passes_guard_and_full_import_succeeds(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    data = _xlsx_bytes(SCHEDULE_HEADER, [["合成课程", "星期一", "1-2", "1-16", "张老师", "A101"]])
    G.guard_xlsx(data)

    preview = _preview_upload(client, headers, _preview_meta("xlsx"), data, "schedule.xlsx")
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["base_revision"] == 0
    assert body["identity_status"] == "user_attested"
    assert body["adapter_version"] == "p1-v1"
    assert len(body["records"]) == 1
    assert body["records"][0]["course_name"] == "合成课程"
    assert body["records"][0]["weeks"] == list(range(1, 17))

    commit = client.post(
        f"{API}/academics/imports/{body['batch_id']}/commit",
        json={
            "expected_revision": body["base_revision"],
            "preview_hash": body["preview_hash"],
            "idempotency_key": "guard-c1-openpyxl",
            "explicit_confirmation": True,
            "scope": "partial",
        },
        headers=headers,
    )
    assert commit.status_code == 200, commit.text
    assert commit.json() == {"committed": True, "record_count": 1, "revision": 1}
    meeting = db_session.query(CourseMeeting).filter_by(user_id=user.id).one()
    assert (meeting.course_name, meeting.weekday, meeting.section_start, meeting.section_end) == (
        "合成课程",
        1,
        1,
        2,
    )


def test_c1_sheet100_passes_guard_for_both_target_forms(client, db_session):
    _make_user(db_session)
    headers = _login(client)
    base = _xlsx_bytes(SCHEDULE_HEADER, [["合成课程", 1, "3-4", "1-8(单)", "", ""]])
    for absolute in (False, True):
        sample = _sheet100(base, absolute_target=absolute)
        G.guard_xlsx(sample)
        preview = _preview_upload(
            client, headers, _preview_meta("xlsx"), sample, "sheet100.xlsx"
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["record_count"] == 1


def test_c1_package_relationships_and_content_types_are_allowed():
    # 普通 openpyxl 包天然包含 package content types；守卫必须放行（不得子串拒绝）。
    data = _xlsx_bytes(GRADE_HEADER, [["合成课程", "90", "2", "2026-2027-1"]])
    entries = _read_zip(data)
    content_types = entries["[Content_Types].xml"].decode("utf-8")
    assert "application/vnd.openxmlformats-package.relationships+xml" in content_types
    rels = entries["_rels/.rels"].decode("utf-8")
    assert "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" in rels
    G.guard_xlsx(data)


# ---------------------------------------------------------------------------
# c2：XLSX 容器负例逐条错误码
# ---------------------------------------------------------------------------
def test_c2_unknown_extra_part_is_forbidden():
    data = _xlsx_bytes(SCHEDULE_HEADER, [["合成课程", 1, 1, "1-16", "", ""]])
    entries = _read_zip(data)
    entries["extras/raw.html"] = b"<html>not allowed</html>"
    with pytest.raises(AppError) as caught:
        G.guard_xlsx(_write_zip(entries))
    _assert_app_error(caught, 400, "XLSX_FORBIDDEN_PART")


def test_c2_docx_renamed_is_forbidden():
    with pytest.raises(AppError) as caught:
        G.guard_xlsx(_docx_bytes())
    _assert_app_error(caught, 400, "XLSX_FORBIDDEN_PART")


def test_c2_zip_bomb_budget_member_count_and_encryption_and_unsafe_paths():
    clean = _xlsx_bytes(SCHEDULE_HEADER, [["合成课程", 1, 1, "1-16", "", ""]])
    entries = _read_zip(clean)

    bomb = dict(entries)
    bomb["contract.txt"] = b"\x00" * (2 * 1024 * 1024)
    with pytest.raises(AppError) as caught:
        G.guard_xlsx(_write_zip(bomb))
    _assert_app_error(caught, 413, "XLSX_ZIP_BUDGET_EXCEEDED")

    many = dict(entries)
    for index in range(130):
        many[f"xl/theme/theme{100 + index}.xml"] = b"<theme/>"
    with pytest.raises(AppError) as caught:
        G.guard_xlsx(_write_zip(many))
    _assert_app_error(caught, 413, "XLSX_ZIP_BUDGET_EXCEEDED")

    encrypted = _patch_encrypted_flag(clean)
    assert zipfile.ZipFile(io.BytesIO(encrypted)).infolist()[0].flag_bits & 0x1
    with pytest.raises(AppError) as caught:
        G.guard_xlsx(encrypted)
    _assert_app_error(caught, 400, "XLSX_ENCRYPTED_PART")

    traversal = dict(entries)
    traversal["../evil.xml"] = b"<x/>"
    with pytest.raises(AppError) as caught:
        G.guard_xlsx(_write_zip(traversal))
    _assert_app_error(caught, 400, "XLSX_UNSAFE_PATH")

    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
        archive.writestr("xl/workbook.xml", entries["xl/workbook.xml"])
    with pytest.raises(AppError) as caught:
        G.guard_xlsx(stream.getvalue())
    _assert_app_error(caught, 400, "XLSX_UNSAFE_PATH")


def test_c2_dtd_and_entity_rejected_before_expansion_utf8_and_utf16():
    clean = _xlsx_bytes(SCHEDULE_HEADER, [["合成课程", 1, 1, "1-16", "", ""]])
    entries = _read_zip(clean)
    namespace = "http://schemas.openxmlformats.org/package/2006/content-types"
    dtd = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<!DOCTYPE Types [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        f'<Types xmlns="{namespace}"></Types>'
    ).encode("utf-8")
    utf16 = (
        '<?xml version="1.0" encoding="utf-16"?>'
        '<!DOCTYPE Types [<!ENTITY xxe "expanded">]>'
        f'<Types xmlns="{namespace}"></Types>'
    ).encode("utf-16")
    for payload in (dtd, utf16):
        broken = dict(entries)
        broken["[Content_Types].xml"] = payload
        with pytest.raises(AppError) as caught:
            G.guard_xlsx(_write_zip(broken))
        _assert_app_error(caught, 400, "XML_DTD_FORBIDDEN")


def test_c2_worksheet_dtd_rejected_utf8_utf16_and_route_stays_clean(
    client, db_session, b01_files_dir
):
    clean = _xlsx_bytes(SCHEDULE_HEADER, [["合成课程", 1, 1, "1-16", "", ""]])
    entries = _read_zip(clean)
    sheet_text = entries["xl/worksheets/sheet1.xml"].decode("utf-8")
    injected = '<!DOCTYPE worksheet [<!ENTITY synthetic "harmless">]>' + sheet_text
    payloads = {
        "utf-8": _write_zip(
            {**entries, "xl/worksheets/sheet1.xml": injected.encode("utf-8")}
        ),
        "utf-16": _write_zip(
            {**entries, "xl/worksheets/sheet1.xml": injected.encode("utf-16")}
        ),
    }
    assert set(payloads) == {"utf-8", "utf-16"}
    for data in payloads.values():
        with pytest.raises(AppError) as caught:
            G.guard_xlsx(data)
        _assert_app_error(caught, 400, "XML_DTD_FORBIDDEN")

    _make_user(db_session)
    headers = _login(client)
    before_counts = _counts(db_session)
    before_files = _tree(Path(b01_files_dir))
    for data in payloads.values():
        response = _preview_upload(client, headers, _preview_meta("xlsx"), data, "sample.xlsx")
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "XML_DTD_FORBIDDEN", response.text
    db_session.expire_all()
    assert _counts(db_session) == before_counts
    assert _tree(Path(b01_files_dir)) == before_files


def test_c2_unsupported_parts_win_over_unknown_part_with_415():
    clean = _xlsx_bytes(SCHEDULE_HEADER, [["合成课程", 1, 1, "1-16", "", ""]])
    entries = _read_zip(clean)
    for extra in (
        "xl/drawings/drawing1.xml",
        "xl/charts/chart1.xml",
        "xl/media/image1.png",
        "xl/tables/table1.xml",
        "customXml/item1.xml",
        "xl/embeddings/oleObject1.bin",
        "xl/vbaProject.bin",
    ):
        broken = dict(entries)
        broken[extra] = b"<x/>"
        with pytest.raises(AppError) as caught:
            G.guard_xlsx(_write_zip(broken))
        _assert_app_error(caught, 415, "XLSX_FEATURE_UNSUPPORTED")


def test_c2_unsupported_415_priority_is_independent_of_member_order():
    clean = _xlsx_bytes(SCHEDULE_HEADER, [["合成课程", 1, 1, "1-16", "", ""]])
    entries = _read_zip(clean)
    for order in (
        (("extras/raw.html", b"<html/>"), ("xl/tables/table1.xml", b"<table/>")),
        (("xl/tables/table1.xml", b"<table/>"), ("extras/raw.html", b"<html/>")),
    ):
        mixed = dict(entries)
        for name, value in order:
            mixed[name] = value
        with pytest.raises(AppError) as caught:
            G.guard_xlsx(_write_zip(mixed))
        _assert_app_error(caught, 415, "XLSX_FEATURE_UNSUPPORTED")


def test_c2_content_type_mismatch_forbidden():
    clean = _xlsx_bytes(SCHEDULE_HEADER, [["合成课程", 1, 1, "1-16", "", ""]])
    entries = _read_zip(clean)
    broken = dict(entries)
    broken["[Content_Types].xml"] = entries["[Content_Types].xml"].replace(
        b"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml",
        b"text/html",
    )
    with pytest.raises(AppError) as caught:
        G.guard_xlsx(_write_zip(broken))
    _assert_app_error(caught, 400, "XLSX_FORBIDDEN_PART")


def test_c2_external_links_traversal_orphan_and_sheet_relationships():
    clean = _xlsx_bytes(SCHEDULE_HEADER, [["合成课程", 1, 1, "1-16", "", ""]])
    entries = _read_zip(clean)

    external = dict(entries)
    external["_rels/.rels"] = entries["_rels/.rels"].replace(
        b"</Relationships>",
        b'<Relationship Id="rId9" '
        b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        b'Target="http://evil.example/x" TargetMode="External"/></Relationships>',
    )
    with pytest.raises(AppError) as caught:
        G.guard_xlsx(_write_zip(external))
    _assert_app_error(caught, 400, "XLSX_EXTERNAL_LINK_FORBIDDEN")

    traversal = dict(entries)
    traversal["xl/_rels/workbook.xml.rels"] = entries["xl/_rels/workbook.xml.rels"].replace(
        b"worksheets/sheet1.xml", b"../../evil.xml"
    )
    with pytest.raises(AppError) as caught:
        G.guard_xlsx(_write_zip(traversal))
    _assert_app_error(caught, 400, "XLSX_FORBIDDEN_PART")

    orphan = dict(entries)
    orphan["xl/theme/theme2.xml"] = b'<theme xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>'
    orphan["[Content_Types].xml"] = entries["[Content_Types].xml"].replace(
        b"</Types>",
        b'<Override PartName="/xl/theme/theme2.xml" '
        b'ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
        b"</Types>",
    )
    with pytest.raises(AppError) as caught:
        G.guard_xlsx(_write_zip(orphan))
    _assert_app_error(caught, 400, "XLSX_FORBIDDEN_PART")

    sheet_rels = dict(entries)
    sheet_rels["xl/worksheets/_rels/sheet1.xml.rels"] = (
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        b'<Relationship Id="rId1" '
        b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
        b'Target="https://example.com"/></Relationships>'
    )
    with pytest.raises(AppError) as caught:
        G.guard_xlsx(_write_zip(sheet_rels))
    _assert_app_error(caught, 400, "XLSX_FORBIDDEN_PART")


def test_c2_route_rejections_leave_zero_increments(client, db_session, b01_files_dir):
    _make_user(db_session)
    headers = _login(client)
    clean = _xlsx_bytes(SCHEDULE_HEADER, [["合成课程", 1, 1, "1-16", "", ""]])
    entries = _read_zip(clean)
    samples: list[tuple[bytes, int, str]] = []

    unsupported = dict(entries)
    unsupported["xl/drawings/drawing1.xml"] = b"<x/>"
    samples.append((_write_zip(unsupported), 415, "XLSX_FEATURE_UNSUPPORTED"))

    extra = dict(entries)
    extra["extras/raw.html"] = b"<html/>"
    samples.append((_write_zip(extra), 400, "XLSX_FORBIDDEN_PART"))

    samples.append((_docx_bytes(), 400, "XLSX_FORBIDDEN_PART"))

    dtd = dict(entries)
    dtd["[Content_Types].xml"] = (
        '<!DOCTYPE Types [<!ENTITY x "y">]>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"></Types>'
    ).encode("utf-16")
    samples.append((_write_zip(dtd), 400, "XML_DTD_FORBIDDEN"))

    samples.append((b"\xd0\xcf\x11\xe0legacy", 400, "LEGACY_XLS_UNSUPPORTED"))

    before_counts = _counts(db_session)
    before_files = _tree(Path(b01_files_dir))
    for data, status, code in samples:
        response = _preview_upload(client, headers, _preview_meta("xlsx"), data, "sample.xlsx")
        assert response.status_code == status, (code, response.text)
        assert response.json()["code"] == code, (code, response.text)
        db_session.expire_all()
        assert _counts(db_session) == before_counts
        assert _tree(Path(b01_files_dir)) == before_files
        assert before_counts == {
            "academic_import_batch": 0,
            "academic_import_record": 0,
            "academic_import_audit": 0,
            "course_meeting": 0,
            "grade_attempt": 0,
            "mutation_record": 0,
        }


# ---------------------------------------------------------------------------
# c3：文本反例与误杀正例
# ---------------------------------------------------------------------------
def test_c3_six_legacy_samples_are_rejected_with_correct_reason(client, db_session):
    _make_user(db_session)
    headers = _login(client)
    samples: list[tuple[str, bytes, int, set[str]]] = [
        (
            "csv",
            "<html><body>成绩</body></html>".encode("utf-16"),
            400,
            {"HTML_CONTENT_FORBIDDEN"},
        ),
        ("csv", b"SGVsbG8gQ29va2ll", 422, {"TOO_FEW_COLUMNS", "NO_DATA_ROWS", "MISSING_FIELD"}),
        (
            "csv",
            b"%2568%2574%2574%2570%253A%252F%252Fexample.com",
            422,
            {"TOO_FEW_COLUMNS", "NO_DATA_ROWS", "MISSING_FIELD"},
        ),
        ("csv", b"<div><p>fragment</p></div>", 400, {"HTML_CONTENT_FORBIDDEN"}),
    ]
    for source_format, data, status, allowed in samples:
        response = _preview_upload(client, headers, _preview_meta(source_format), data, "s.csv")
        assert response.status_code == status, (source_format, data[:20], response.text)
        assert response.json()["code"] in allowed, response.text

    clean = _xlsx_bytes(SCHEDULE_HEADER, [["合成课程", 1, 1, "1-16", "", ""]])
    entries = _read_zip(clean)
    entries["extras/raw.html"] = b"<html/>"
    response = _preview_upload(client, headers, _preview_meta("xlsx"), _write_zip(entries), "s.xlsx")
    assert response.status_code == 400 and response.json()["code"] == "XLSX_FORBIDDEN_PART"

    attached = _text_pdf(
        ["Course Name\tScore\tCredit\tTerm", "Intro to Cookie\tExcellent\t2\t2026-2027-1"],
        extra_catalog=b"/Names << /EmbeddedFiles 6 0 R >>",
        extra_objects={
            6: b"<< /Type /Filespec /F (a.txt) /EF << /F 7 0 R >> >>",
            7: b"<< /Length 3 >>\nstream\nabc\nendstream",
        },
    )
    response = _preview_upload(client, headers, _preview_meta("pdf", kind="grades"), attached, "s.pdf")
    assert response.status_code == 400 and response.json()["code"] == "PDF_ATTACHMENT_FORBIDDEN"


def test_c3_https_link_pdf_passes_and_parses_non_numeric_score(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    link = (
        b"<< /Type /Annot /Subtype /Link /Rect [72 700 200 720] "
        b"/A << /S /URI /URI (https://example.com/scores) >> >>"
    )
    action = b"<< /S /URI /URI (https://example.com/scores) >>"
    data = _text_pdf(
        ["Course Name\tScore\tCredit\tTerm", "Intro to Cookie\tExcellent\t2\t2026-2027-1"],
        annots=[(link, action)],
    )
    assert parse_pdf_bytes(data)["ok"] is True
    preview = _preview_upload(client, headers, _preview_meta("pdf", kind="grades"), data, "grades.pdf")
    assert preview.status_code == 200, preview.text
    body = preview.json()
    record = body["records"][0]
    assert record["course_name"] == "Intro to Cookie"
    assert record["score_raw"] == "Excellent"
    assert record["score_numeric"] is None
    assert float(record["credit"]) == 2.0
    commit = client.post(
        f"{API}/academics/imports/{body['batch_id']}/commit",
        json={
            "expected_revision": 0,
            "preview_hash": body["preview_hash"],
            "idempotency_key": "guard-c3-pdf",
            "explicit_confirmation": True,
            "scope": "partial",
        },
        headers=headers,
    )
    assert commit.status_code == 200, commit.text
    row = db_session.query(GradeAttempt).filter_by(user_id=user.id).one()
    assert (row.course_name, row.score_raw, row.score_numeric) == ("Intro to Cookie", "Excellent", None)


def test_c3_adapter_pdf_non_numeric_aliases_and_tabs():
    text = (
        "Course Name\tScore\tCredit\tTerm\n"
        "Intro to Cookie\t优秀\t2\t2026-2027-1\n"
        "Course Name\tScore\tCredit\tTerm\n"
        "Advanced Cookies\t缓考\t\t2026-2027-1"
    )
    records, warnings = adapters.parse_pdf_text(text, term="2026-2027-1")
    assert warnings and "跳过重复表头" in warnings[0]
    assert records[0][0]["course_name"] == "Intro to Cookie"
    assert records[0][0]["score_raw"] == "优秀"
    assert records[0][0]["credit"] == "2"
    assert records[1][0]["credit"] is None


def test_c3_legal_course_values_are_not_misread_as_files():
    from app.academics import schemas

    values = [
        "SGVsbG8gQ29va2ll",
        "%2568%2574%2574%2570",
        "<div>&lt;not a file&gt;</div>",
        "  +Intro to Cookie  ",
        "=SUM(A1:A2)",
        "@import 'x'",
    ]
    for value in values:
        dto = schemas.normalize_schedule(
            {
                "course_name": value,
                "weekday": 1,
                "section_start": 1,
                "section_end": 1,
                "weeks": [1],
                "term": "2026-2027-1",
            },
            "2026-2027-1",
        )
        assert dto["course_name"] == value


# ---------------------------------------------------------------------------
# c4：预算真实生效
# ---------------------------------------------------------------------------
def test_c4_5106_objects_rejected_before_business_parsing():
    extras = {number: b"<< >>" for number in range(6, 5111)}
    data = _text_pdf(["filler text"], extra_objects=extras)
    with pytest.raises(AppError) as caught:
        run_pdf_worker(data)
    _assert_app_error(caught, 413, "PDF_TOO_MANY_OBJECTS")
    assert MAX_PDF_OBJECTS == 5000


def test_c4_decoded_stream_total_includes_unfiltered_streams():
    import zlib

    decoded = 31 * 1024 * 1024 + 512 * 1024
    compressed = zlib.compress(b" " * decoded)
    unfiltered = b" " * (1024 * 1024)
    data = _text_pdf(
        ["Synthetic budget content"],
        extra_objects={
            6: b"<< /Length "
            + str(len(compressed)).encode("ascii")
            + b" /Filter /FlateDecode >>\nstream\n"
            + compressed
            + b"\nendstream",
            7: b"<< /Length "
            + str(len(unfiltered)).encode("ascii")
            + b" >>\nstream\n"
            + unfiltered
            + b"\nendstream",
        },
    )
    with pytest.raises(PdfFailure) as caught:
        parse_pdf_bytes(data)
    assert (caught.value.code, caught.value.status) == (
        "PDF_STREAM_BUDGET_EXCEEDED",
        413,
    )


def test_c4_decoded_stream_budget_is_closed_interval_at_32MiB():
    import zlib

    from app.academics.pdf_worker import MAX_DECODED_STREAM_BYTES

    assert MAX_DECODED_STREAM_BYTES == 32 * 1024 * 1024
    content = b"BT /F1 12 Tf 20 700 Td (Synthetic budget boundary content) Tj ET"

    def stream(data: bytes, *, flate: bool = False) -> bytes:
        extra = b" /Filter /FlateDecode" if flate else b""
        return (
            b"<< /Length "
            + str(len(data)).encode("ascii")
            + extra
            + b" >>\nstream\n"
            + data
            + b"\nendstream"
        )

    def build(*, pad_extra: int = 0, trailing: bytes = b"") -> bytes:
        padding = b" " * (MAX_DECODED_STREAM_BYTES - len(content) + pad_extra)
        compressed = zlib.compress(padding)
        return _pdf(
            {
                1: b"<< /Type /Catalog /Pages 2 0 R >>",
                2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
                4: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
                5: stream(content),
                6: stream(compressed, flate=True),
                7: stream(trailing),
            }
        )

    # 恰好 32 MiB 后再跟一个 0 字节流：闭区间，必须接受。
    exact = build()
    assert parse_pdf_bytes(exact)["ok"] is True

    # 32 MiB + 1：明确拒绝。
    with pytest.raises(PdfFailure) as caught:
        parse_pdf_bytes(build(pad_extra=1))
    assert (caught.value.code, caught.value.status) == (
        "PDF_STREAM_BUDGET_EXCEEDED",
        413,
    )

    # 已到 32 MiB 后再来 1 字节正增量：同样拒绝，只有 0 字节可放行。
    with pytest.raises(PdfFailure) as caught:
        parse_pdf_bytes(build(trailing=b"x"))
    assert (caught.value.code, caught.value.status) == (
        "PDF_STREAM_BUDGET_EXCEEDED",
        413,
    )


def test_c4_indirect_dictionary_nesting_depth_is_per_path():
    deep = {number: f"<< /Next {number + 1} 0 R >>".encode("ascii") for number in range(6, 77)}
    deep[77] = b"<< >>"
    data = _text_pdf(["Synthetic deep chain content"], extra_objects=deep)
    with pytest.raises(PdfFailure) as caught:
        parse_pdf_bytes(data)
    assert (caught.value.code, caught.value.status) == ("PDF_NESTING_TOO_DEEP", 413)


def _cyclic_231_container_pdf() -> bytes:
    """11 个 hub × 20 个字典尾链；尾端 /Back 指向前一 hub，构成环。

    代码路径验证 231 个互不重复的字典容器简单路径（16→217..236→15→...→6），
    不依赖“间接引用是否另算一层”的解释。
    """
    extras: dict[int, bytes] = {}
    for index in range(11):
        hub = 6 + index
        tail = 17 + index * 20
        down = f"/Down {hub + 1} 0 R " if index < 10 else ""
        extras[hub] = f"<< {down}/Tail {tail} 0 R >>".encode("ascii")
        for offset in range(20):
            number = tail + offset
            if offset < 19:
                extras[number] = f"<< /Next {number + 1} 0 R >>".encode("ascii")
            elif index:
                extras[number] = f"<< /Back {hub - 1} 0 R >>".encode("ascii")
            else:
                extras[number] = b"<< /Leaf (end) >>"
    extras[237] = b"<< /Start 6 0 R >>"
    return _text_pdf(
        ["Synthetic container depth content"],
        extra_catalog=b"/Synthetic 6 0 R",
        extra_objects=extras,
    )


def test_c4_cyclic_graph_231_container_simple_path_rejected_direct_and_worker():
    data = _cyclic_231_container_pdf()
    with pytest.raises(PdfFailure) as caught:
        parse_pdf_bytes(data)
    assert (caught.value.code, caught.value.status) == ("PDF_NESTING_TOO_DEEP", 413)

    with pytest.raises(AppError) as caught:
        run_pdf_worker(data)
    _assert_app_error(caught, 413, "PDF_NESTING_TOO_DEEP")


def test_c4_timeout_kills_and_reaps_worker_without_orphans():
    assert PDF_PARSE_TIMEOUT_SECONDS == 3.0
    before_active = len(getattr(subprocess, "_active", None) or [])
    for _ in range(3):
        started = time.monotonic()
        with pytest.raises(AppError) as caught:
            run_pdf_worker(b"%PDF-1.7 timeout probe", timeout=0.0001)
        _assert_app_error(caught, 408, "PDF_PARSE_TIMEOUT")
        assert time.monotonic() - started < 5.0
    assert len(getattr(subprocess, "_active", None) or []) == before_active


def test_c4_worker_spawn_has_no_db_or_app_main_side_effects(tmp_path: Path):
    env = _worker_env()
    assert "DATABASE_URL" not in env
    assert "MODEL_PROVIDER" not in env
    sentinel = tmp_path / "should-not-exist.db"
    env = dict(env)
    env["DATABASE_URL"] = f"sqlite:///{sentinel.as_posix()}"
    env["MODEL_PROVIDER"] = "openai"
    code = (
        "import sys, json; "
        "sys.path.insert(0, r'%s'); "
        "import app.academics.pdf_worker; "
        "print(json.dumps({"
        "'main': 'app.main' in sys.modules, "
        "'db': 'app.core.db' in sys.modules, "
        "'config': 'app.core.config' in sys.modules}))"
    ) % (Path(__file__).resolve().parents[1].as_posix(),)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(Path(__file__).resolve().parents[1]),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload == {"main": False, "db": False, "config": False}
    assert not sentinel.exists()


def test_c4_parser_budgets_rows_columns_cells_and_chars():
    with pytest.raises(AppError) as caught:
        adapters.parse_delimited(
            "课程名称,成绩\n" + "\n".join("课程%d,90" % index for index in range(5001)),
            kind="grades",
            term="2026-2027-1",
            delimiter=",",
        )
    _assert_app_error(caught, 422, "TOO_MANY_ROWS")

    with pytest.raises(AppError) as caught:
        adapters.parse_delimited(
            ",".join("列%d" % index for index in range(65)) + "\n" + ",".join("x" for _ in range(65)),
            kind="grades",
            term="2026-2027-1",
            delimiter=",",
        )
    _assert_app_error(caught, 422, "TOO_MANY_COLUMNS")

    long_cell = _xlsx_bytes(GRADE_HEADER, [["x" * 1001, "90", "2", "2026-2027-1"]])
    with pytest.raises(AppError) as caught:
        adapters.parse_xlsx(long_cell, kind="grades", term="2026-2027-1")
    _assert_app_error(caught, 422, "CELL_TOO_LONG")

    import openpyxl

    header = ["课程名称", "成绩", "学分", "学年学期", "课程性质", "绩点"]
    row = ["合成课程", "90", "2", "2026-2027-1", "必修", "4.0"]
    workbook = openpyxl.Workbook()
    for index in range(2):
        sheet = workbook.active if index == 0 else workbook.create_sheet()
        sheet.title = f"Sheet{index + 1}"
        sheet.append(header)
        for _ in range(4200):
            sheet.append(row)
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    many_cells = stream.getvalue()
    G.guard_xlsx(many_cells)
    with pytest.raises(AppError) as caught:
        adapters.parse_xlsx(many_cells, kind="grades", term="2026-2027-1")
    _assert_app_error(caught, 422, "TOO_MANY_CELLS")


def test_c4_data_row_trailing_empty_columns_count_toward_64():
    # 表头 2 列、数据行 65 列（尾部 63 个空列）：不得裁剪后再判宽而放行。
    wide = "课程名称,成绩\nSynthetic,90" + "," * 63
    for delimiter, text in ((",", wide), ("\t", wide.replace(",", "\t"))):
        with pytest.raises(AppError) as caught:
            adapters.parse_delimited(
                text, kind="grades", term="2026-2027-1", delimiter=delimiter
            )
        _assert_app_error(caught, 422, "TOO_MANY_COLUMNS")

    # 边界正例：恰好 64 列（尾部 62 个空列）仍可解析，证明上限是闭区间。
    boundary = "课程名称,成绩\nSynthetic,90" + "," * 62
    records, warnings = adapters.parse_delimited(
        boundary, kind="grades", term="2026-2027-1", delimiter=","
    )
    assert len(records) == 1
    assert records[0][0]["course_name"] == "Synthetic"
    assert records[0][0]["score_raw"] == "90"
    assert warnings == []


def test_c4_late_sheet_header_beyond_first_10_rows_is_rejected_not_dropped():
    import openpyxl

    workbook = openpyxl.Workbook()
    visible = workbook.active
    visible.title = "Sheet1"
    visible.append(["课程名称", "成绩"])
    visible.append(["Visible course", "90"])
    late = workbook.create_sheet("LateData")
    late.cell(11, 1, "课程名称")
    late.cell(11, 2, "成绩")
    late.cell(12, 1, "Silently dropped course")
    late.cell(12, 2, "80")
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    data = stream.getvalue()
    G.guard_xlsx(data)
    with pytest.raises(AppError) as caught:
        adapters.parse_xlsx(data, kind="grades", term="2026-2027-1")
    _assert_app_error(caught, 422, "INVALID_LAYOUT")


def test_c4_late_sheet_budget_boundary_5000_and_5001_and_http_zero_increment(
    client, db_session, b01_files_dir
):
    # 无表头扫描：10 行后到预算内（第 5000 行）仍必须 INVALID_LAYOUT；
    # 触及第 5001 行必须 TOO_MANY_ROWS，不能 break 后静默丢弃整张表。
    for first_row, code in (
        (5000, "INVALID_LAYOUT"),
        (5001, "TOO_MANY_ROWS"),
        (5002, "TOO_MANY_ROWS"),
    ):
        data = _late_sheet_xlsx(first_row)
        G.guard_xlsx(data)
        with pytest.raises(AppError) as caught:
            adapters.parse_xlsx(data, kind="grades", term="2026-2027-1")
        _assert_app_error(caught, 422, code)

    _make_user(db_session)
    headers = _login(client)
    before_counts = _counts(db_session)
    files = Path(b01_files_dir)
    before_files = _tree(files)
    response = _preview_upload(
        client,
        headers,
        _preview_meta("xlsx", kind="grades"),
        _late_sheet_xlsx(5001),
        "late-5001.xlsx",
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "TOO_MANY_ROWS", response.text
    db_session.rollback()
    assert _counts(db_session) == before_counts
    assert before_counts == {
        "academic_import_batch": 0,
        "academic_import_record": 0,
        "academic_import_audit": 0,
        "course_meeting": 0,
        "grade_attempt": 0,
        "mutation_record": 0,
    }
    assert _tree(files) == before_files


def test_c4_cell_budget_xlsx_and_pdf_text_budget():
    import openpyxl

    workbook = openpyxl.Workbook()
    default = workbook.active
    default.title = "Sheet1"
    default.append(SCHEDULE_HEADER)
    default.append(["合成课程", 1, 1, "1-16", "", ""])
    for index in range(2, 12):
        sheet = workbook.create_sheet(f"Sheet{index}")
        sheet.append(SCHEDULE_HEADER)
        sheet.append(["合成课程", 1, 1, "1-16", "", ""])
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    data = stream.getvalue()
    G.guard_xlsx(data)
    with pytest.raises(AppError) as caught:
        adapters.parse_xlsx(data, kind="schedule", term="2026-2027-1")
    _assert_app_error(caught, 422, "TOO_MANY_SHEETS")

    long_text = "x" * 200001
    pdf = _text_pdf([long_text])
    with pytest.raises(PdfFailure) as caught:
        parse_pdf_bytes(pdf)
    assert (caught.value.code, caught.value.status) == ("PDF_TEXT_TOO_LONG", 413)


def test_c4_concurrency_pool_caps_global_and_per_user():
    from app.academics.pdf_worker import PDF_POOL

    assert PDF_POOL.max_parallel == 2

    local = PdfWorkerPool(max_parallel=10, per_user=4)
    with ExitStack() as stack:
        for _ in range(4):
            stack.enter_context(local.slot(7))
        with pytest.raises(AppError) as caught:
            local.slot(7).__enter__()
        _assert_app_error(caught, 429, "TOO_MANY_PARSES")

    capped = PdfWorkerPool(max_parallel=1, per_user=4)
    entered = threading.Event()
    manager = capped.slot(1)
    manager.__enter__()
    try:
        def worker() -> None:
            with capped.slot(2):
                entered.set()

        thread = threading.Thread(target=worker)
        thread.start()
        assert not entered.wait(0.3)
    finally:
        manager.__exit__(None, None, None)
    assert entered.wait(5.0)
    thread.join(timeout=5.0)
    assert not thread.is_alive()


def test_c4_unknown_content_type_and_multipart_limits(client, db_session, b01_files_dir):
    _make_user(db_session)
    headers = _login(client)
    response = client.post(
        f"{API}/academics/imports",
        content=b"{}",
        headers={**headers, "Content-Type": "text/plain"},
    )
    assert response.status_code == 415 and response.json()["code"] == "UNSUPPORTED_CONTENT_TYPE"

    big_text = "a" * (512 * 1024 + 8)
    response = client.post(
        f"{API}/academics/imports",
        json={
            **_preview_meta("csv"),
            "raw_text": big_text,
        },
        headers=headers,
    )
    assert response.status_code == 413 and response.json()["code"] == "TEXT_TOO_LARGE"

    unknown = {
        "meta": (None, json.dumps(_preview_meta("csv")).encode("utf-8")),
        "file": ("a.csv", b"a,b\n1,2", "text/csv"),
        "extra": (None, b"x"),
    }
    response = client.post(f"{API}/academics/imports", files=unknown, headers=headers)
    assert response.status_code == 422 and response.json()["code"] == "UNKNOWN_FIELD"

    before_files = _tree(Path(b01_files_dir))
    oversized = b"PK\x03\x04" + b"A" * (10 * 1024 * 1024 + 64)
    response = _preview_upload(client, headers, _preview_meta("xlsx"), oversized, "big.xlsx")
    assert response.status_code == 413 and response.json()["code"] == "FILE_TOO_LARGE"
    assert _tree(Path(b01_files_dir)) == before_files


def test_guard_module_never_uses_uploadfile_or_temp_files():
    source = Path(G.__file__).read_text(encoding="utf-8")
    assert "UploadFile" not in source
    assert "SpooledTemporaryFile" not in source
    assert "NamedTemporaryFile" not in source
    assert "mkstemp" not in source
