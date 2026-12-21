"""B09-1 c1–c9：仅合成文件的二维课表导入 HTTP 契约。"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from datetime import datetime
from xml.etree import ElementTree as ET

import openpyxl
import pytest
from sqlalchemy import func, select

from app.academics import service
from app.auth.service import hash_password
from app.db.models import (
    AcademicImportAudit,
    AcademicImportBatch,
    AcademicImportRecord,
    CourseMeeting,
    GradeAttempt,
    MutationRecord,
    User,
)

API = "/api/v1/academics/imports"
ORIGIN = "http://127.0.0.1:8000"
TERM = "2025-2026-1"
PASSWORD = "b09-grid-synthetic-password"
GRID_HEADER = ["节次", "周一", "周二", "周三", "周四", "周五", "周六", "周日"]
COURSE = "数据结构\n张三\nA101\n1-3周"
NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
MODELS = (
    AcademicImportBatch,
    AcademicImportRecord,
    AcademicImportAudit,
    CourseMeeting,
    GradeAttempt,
    MutationRecord,
)


@pytest.fixture
def grid_actor(client, db_session):
    user = User(
        id=9009,
        username="b09_grid_synthetic",
        password_hash=hash_password(PASSWORD),
        role="student",
        display_name="合成学生",
        department="测试学院",
        grade="2023级",
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(user)
    db_session.commit()
    login = __import__('tests.owner_support', fromlist=['launch_response']).launch_response(client, user.username)
    assert login.status_code == 200, login.text
    return user, {"Origin": ORIGIN, "X-CSRF-Token": login.json()["csrf_token"]}


def _meta(source_format="xlsx", **overrides):
    result = {
        "kind": "schedule",
        "term": TERM,
        "source_profile": "p1_template",
        "source_format": source_format,
        "scope": "partial",
        "layout": "grid",
    }
    result.update(overrides)
    return result


def _xlsx(rows=None, *, merges=(), sheets=None):
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    for name, data, merged in sheets or [("合成课表", rows or [GRID_HEADER, [1, COURSE]], merges)]:
        sheet = workbook.create_sheet(name)
        for row in data:
            sheet.append(row)
        for reference in merged:
            sheet.merge_cells(reference)
    buffer = io.BytesIO()
    workbook.save(buffer)
    workbook.close()
    return buffer.getvalue()


def _rewrite_zip(data, replacements):
    """只变换内存内的合成 ZIP，stored 避免把压缩比守卫误作网格预算。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(
        buffer, "w", compression=zipfile.ZIP_STORED
    ) as target:
        for name in source.namelist():
            payload = source.read(name)
            transform = replacements.get(name)
            target.writestr(name, transform(payload) if transform else payload)
    return buffer.getvalue()


def _sheet_transform(data, change, name="xl/worksheets/sheet1.xml"):
    def transform(payload):
        root = ET.fromstring(payload)
        change(root)
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    return _rewrite_zip(data, {name: transform})


def _file_preview(client, headers, data, *, source_format="xlsx", meta=None):
    return client.post(
        API,
        headers=headers,
        files={
            "meta": (None, json.dumps(meta or _meta(source_format), ensure_ascii=False).encode("utf-8")),
            "file": (f"synthetic.{source_format}", data, "application/octet-stream"),
        },
    )


def _text(rows, delimiter=","):
    buffer = io.StringIO(newline="")
    csv.writer(buffer, delimiter=delimiter, lineterminator="\n").writerows(rows)
    return buffer.getvalue()


def _grid_preview(client, headers, *, rows=None, merges=(), sheets=None):
    return _file_preview(client, headers, _xlsx(rows, merges=merges, sheets=sheets))


def _assert_error(response, code="VALIDATION_ERROR", status=422):
    assert response.status_code == status, response.text
    assert response.json()["code"] == code, response.text


def _assert_no_import_writes(db):
    db.rollback()
    assert {
        model.__tablename__: db.scalar(select(func.count()).select_from(model))
        for model in MODELS
    } == {model.__tablename__: 0 for model in MODELS}


def _commit(client, headers, batch, key="b09-grid-commit"):
    return client.post(
        f"{API}/{batch['batch_id']}/commit",
        headers=headers,
        json={
            "expected_revision": batch["base_revision"],
            "preview_hash": batch["preview_hash"],
            "idempotency_key": key,
            "explicit_confirmation": True,
            "scope": batch["scope"],
        },
    )


def _old_b08_hash(source_format):
    """冻结前算法的独立字面向量；不调用新/旧 schemas 的任何函数。"""
    dto = {
        "course_name": "B08 table sample", "teacher": "Teacher", "location": "A101",
        "weekday": 1, "section_start": 1, "section_end": 2,
        "weeks": [1, 2, 3], "term": TERM,
        "record_key": 's|["2025-2026-1","B08 table sample",1,1,"1,2,3"]',
    }
    old_payload = {
        "user_id": 9009, "kind": "schedule", "term": TERM, "scope": "partial",
        "source_profile": "p1_template", "source_format": source_format,
        "identity_status": "user_attested", "adapter_version": "p1-v1",
        "base_revision": 0, "records": [dto],
    }
    return hashlib.sha256(json.dumps(
        old_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()


@pytest.mark.parametrize("carrier", ["raw_text", "multipart"])
def test_c1_table_omitted_explicit_and_exact_old_hash(client, grid_actor, monkeypatch, carrier):
    _, headers = grid_actor
    monkeypatch.setattr(service, "_now_naive", lambda: datetime(2026, 11, 19, 1, 0))
    text = _text([
        ["课程名称", "星期", "节次", "周次", "教师", "上课地点"],
        ["B08 table sample", "1", "1-2", "1-3", "Teacher", "A101"],
    ])
    base = _meta("csv")
    base.pop("layout")

    def send(meta):
        if carrier == "raw_text":
            return client.post(API, headers=headers, json={**meta, "raw_text": text})
        return _file_preview(client, headers, text.encode(), source_format="csv", meta=meta)

    omitted = send(base)
    explicit = send({**base, "layout": "table"})
    assert omitted.status_code == explicit.status_code == 200
    left, right = omitted.json(), explicit.json()
    assert left["preview_hash"] == right["preview_hash"] == _old_b08_hash("csv")
    assert isinstance(left["batch_id"], int) and isinstance(right["batch_id"], int)
    assert left["batch_id"] != right["batch_id"]
    assert left["expires_at"] == right["expires_at"] == "2026-11-19T01:30:00Z"
    assert omitted.headers["x-request-id"]
    assert explicit.headers["x-request-id"]
    assert omitted.headers["x-request-id"] != explicit.headers["x-request-id"]
    assert "layout" not in left and "layout" not in right
    unstable = {"batch_id", "expires_at", "request_id"}
    assert {key: value for key, value in left.items() if key not in unstable} == {
        key: value for key, value in right.items() if key not in unstable
    }


def test_c1_table_old_rejection_stays_equal(client, grid_actor, db_session):
    _, headers = grid_actor
    meta = _meta("csv", raw_text="unknown,columns\nvalue,value\n")
    meta.pop("layout")
    omitted = client.post(API, headers=headers, json=meta)
    explicit = client.post(API, headers=headers, json={**meta, "layout": "table"})
    _assert_error(omitted, "UNMAPPED_COLUMN")
    _assert_error(explicit, "UNMAPPED_COLUMN")
    assert {k: v for k, v in omitted.json().items() if k != "request_id"} == {
        k: v for k, v in explicit.json().items() if k != "request_id"
    }
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("layout", [None, "", 1, True, "unknown", "Grid", [], {}])
def test_c1_layout_invalid(client, grid_actor, db_session, layout):
    _, headers = grid_actor
    response = client.post(API, headers=headers, json=_meta("csv", layout=layout, raw_text=""))
    _assert_error(response)
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("where", ["record", "json_file_wrapper", "commit"])
def test_c1_layout_only_envelope_scope(client, grid_actor, where):
    _, headers = grid_actor
    record = {
        "course_name": "合成课程", "teacher": None, "location": None,
        "weekday": 1, "section_start": 1, "section_end": 1,
        "weeks": [1], "term": TERM,
    }
    if where == "record":
        response = client.post(API, headers=headers, json=_meta(
            "json", layout="table", records=[{**record, "layout": "table"}]
        ))
    elif where == "json_file_wrapper":
        response = _file_preview(client, headers, json.dumps(
            {"records": [record], "layout": "table"}
        ).encode(), source_format="json", meta=_meta("json", layout="table"))
    else:
        preview = client.post(API, headers=headers, json=_meta(
            "json", layout="table", records=[record]
        ))
        assert preview.status_code == 200, preview.text
        batch = preview.json()
        response = client.post(f"{API}/{batch['batch_id']}/commit", headers=headers, json={
            "expected_revision": 0, "preview_hash": batch["preview_hash"],
            "idempotency_key": "layout-forbidden-commit", "explicit_confirmation": True,
            "scope": "partial", "layout": "table",
        })
    _assert_error(response, "UNKNOWN_FIELD")


@pytest.mark.parametrize("extra,code", [
    ({"identity_status": "user_attested", "unknown": 1}, "IDENTITY_SOURCE_FORBIDDEN"),
    ({"unknown": 1}, "UNKNOWN_FIELD"),
])
def test_c1_layout_preserves_precheck_priority(client, grid_actor, extra, code):
    _, headers = grid_actor
    _assert_error(client.post(API, headers=headers, json=_meta(
        "csv", layout=None, raw_text="", **extra
    )), code)


def test_c1_nonfinite_guard_precedes_layout_validation(client, grid_actor, db_session):
    _, headers = grid_actor
    body = _meta("csv", layout=None, raw_text="", records=[{"weeks": [float("nan")]}])
    response = client.post(
        API, headers={**headers, "Content-Type": "application/json"},
        content=json.dumps(body, allow_nan=True).encode("utf-8"),
    )
    _assert_error(response, "INVALID_NUMBER")
    _assert_no_import_writes(db_session)


def test_c2_xlsx_multiday_multisection_commit_and_section_gaps(client, grid_actor, db_session):
    user, headers = grid_actor
    rows = [GRID_HEADER, [1, COURSE, "", "", "算法\n李四\nB202\n2,4周"], [2],
            ["3-4", "", "", "", "", "", "", "英语\n\n\n1-2周"], [5]]
    response = _grid_preview(client, headers, rows=rows)
    assert response.status_code == 200, response.text
    batch = response.json()
    assert batch["record_count"] == 3
    assert [{k: r[k] for k in (
        "course_name", "teacher", "location", "weekday", "section_start", "section_end", "weeks"
    )} for r in batch["records"]] == [
        dict(course_name="数据结构", teacher="张三", location="A101", weekday=1, section_start=1, section_end=1, weeks=[1, 2, 3]),
        dict(course_name="算法", teacher="李四", location="B202", weekday=4, section_start=1, section_end=1, weeks=[2, 4]),
        dict(course_name="英语", teacher=None, location=None, weekday=7, section_start=3, section_end=4, weeks=[1, 2]),
    ]
    assert all("weeks_csv" not in record and "layout" not in record for record in batch["records"])
    committed = _commit(client, headers, batch)
    assert committed.status_code == 200, committed.text
    db_session.rollback()
    facts = db_session.scalars(select(CourseMeeting).where(
        CourseMeeting.user_id == user.id
    ).order_by(CourseMeeting.weekday)).all()
    assert [(r.course_name, r.weekday, r.section_start, r.section_end, r.weeks_csv) for r in facts] == [
        ("数据结构", 1, 1, 1, "1,2,3"), ("算法", 4, 1, 1, "2,4"), ("英语", 7, 3, 4, "1,2")
    ]


def test_c3_vertical_merge_emits_top_left_once(client, grid_actor):
    _, headers = grid_actor
    response = _grid_preview(client, headers, rows=[GRID_HEADER, [3, COURSE], [4]], merges=["B2:B3"])
    assert response.status_code == 200, response.text
    assert response.json()["record_count"] == 1
    record = response.json()["records"][0]
    assert (record["section_start"], record["section_end"], record["weekday"]) == (3, 4, 1)


@pytest.mark.parametrize("cell,expected", [
    ("数据结构\n\n\n1-3周", (None, None)),
    ("数据结构\n张三\n\n1-3周", ("张三", None)),
    ("数据结构\n\nA101\n1-3周", (None, "A101")),
    ("数据结构\n张三\n\n1-3周\n\n", ("张三", None)),
    ("数据结构\n教师:张三\n地点:A101\n周次:1-3周", ("张三", "A101")),
    ("数据结构\n周次:1-3周", (None, None)),
    ("数据结构\n　教师： 张三　\n 地点: A101 \n　周次：1-3周　", (" 张三　", " A101 ")),
])
def test_c4_cell_fixed_slots_labels_and_raw_values(client, grid_actor, cell, expected):
    _, headers = grid_actor
    response = _grid_preview(client, headers, rows=[GRID_HEADER, [1, cell]])
    assert response.status_code == 200, response.text
    record = response.json()["records"][0]
    assert record["course_name"] == "数据结构"
    assert (record["teacher"], record["location"]) == expected
    assert record["weeks"] == [1, 2, 3]


@pytest.mark.parametrize("cell,code", [
    ("数据结构\n张三\nA101", "WEEK_PARSE_FAILED"),
    ("数据结构\n张三\n\n", "WEEK_PARSE_FAILED"),
    ("数据结构\n教师:张三\nA101\n1-3周", "VALIDATION_ERROR"),
    ("数据结构\n教师:张三\n教师:李四\n周次:1-3周", "VALIDATION_ERROR"),
    ("数据结构\n地点:A101\n地点:B202\n周次:1-3周", "VALIDATION_ERROR"),
    ("数据结构\n周次:1-3周\n周次:2-4周", "VALIDATION_ERROR"),
    ("\n数据结构\n张三\nA101\n1-3周", "VALIDATION_ERROR"),
    ("　\n张三\nA101\n1-3周", "VALIDATION_ERROR"),
    (COURSE + "\n尾随非空", "VALIDATION_ERROR"),
    (COURSE + "\n另一课\n教师\n地点\n1-3周", "GRID_CELL_MULTI_COURSE"),
    (COURSE + "\n另一课\n教师\n地点\n1-3周\n尾随非空", "VALIDATION_ERROR"),
    ("数据结构\n张三\nA101\n\n另一课\n教师\n地点\n1-3周", "WEEK_PARSE_FAILED"),
    ("数据结构\n教师:张三\n周次:1-3周\n英语\n教师:李四\n周次:1-2周", "GRID_CELL_MULTI_COURSE"),
])
def test_c4_cell_invalid_grammar_and_first_block_priority(client, grid_actor, db_session, cell, code):
    _, headers = grid_actor
    _assert_error(_grid_preview(client, headers, rows=[GRID_HEADER, [1, cell]]), code)
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("coordinate,only_formula", [("A2", True), ("B2", True), ("C2", False)])
def test_c4_formula_without_cache_is_never_empty(client, grid_actor, db_session, coordinate, only_formula):
    _, headers = grid_actor
    rows = [GRID_HEADER, [None if coordinate == "A2" else 1, None if only_formula else COURSE]]
    data = _xlsx(rows)

    def add_formula(root):
        row = root.find(f"{{{NS}}}sheetData/{{{NS}}}row[@r='2']")
        old = row.find(f"{{{NS}}}c[@r='{coordinate}']")
        if old is not None:
            row.remove(old)
        cell = ET.SubElement(row, f"{{{NS}}}c", r=coordinate)
        ET.SubElement(cell, f"{{{NS}}}f").text = "1+1"
        ET.SubElement(cell, f"{{{NS}}}v")

    _assert_error(_file_preview(client, headers, _sheet_transform(data, add_formula)))
    _assert_no_import_writes(db_session)


def test_c4_formula_with_cache_parses_like_ordinary_values(client, grid_actor):
    _, headers = grid_actor

    def cache_formulas(root):
        for coordinate, value, kind in [("A2", "3", None), ("B2", COURSE, "str")]:
            cell = root.find(f".//{{{NS}}}c[@r='{coordinate}']")
            cell.clear()
            cell.set("r", coordinate)
            if kind:
                cell.set("t", kind)
            ET.SubElement(cell, f"{{{NS}}}f").text = "SYNTHETIC()"
            ET.SubElement(cell, f"{{{NS}}}v").text = value

    response = _file_preview(client, headers, _sheet_transform(_xlsx(), cache_formulas))
    assert response.status_code == 200, response.text
    record = response.json()["records"][0]
    assert (record["course_name"], record["section_start"], record["weeks"]) == ("数据结构", 3, [1, 2, 3])


@pytest.mark.parametrize("weeks,expected", [
    ("1-16", list(range(1, 17))), (",".join(map(str, range(1, 17))), list(range(1, 17))),
    ("1,3,5", [1, 3, 5]), ("1-4,6,8-9周", [1, 2, 3, 4, 6, 8, 9]),
    ("3,1,2,1-3周", [1, 2, 3]), ("３０周", [30]),
])
def test_c5_weeks_normalized(client, grid_actor, weeks, expected):
    _, headers = grid_actor
    response = _grid_preview(client, headers, rows=[GRID_HEADER, [1, f"合成课\n\n\n{weeks}"]])
    assert response.status_code == 200, response.text
    assert response.json()["records"][0]["weeks"] == expected


@pytest.mark.parametrize("weeks,code", [
    ("1-16(单周)", list(range(1, 17, 2))), ("1-16(双周)", list(range(2, 17, 2))),
    ("1-16（单周）", list(range(1, 17, 2))), ("1-16（双周）", list(range(2, 17, 2))),
    ("1-16(单)", list(range(1, 17, 2))), ("1-16(双)", list(range(2, 17, 2))),
    ("1-16周(调休)", "WEEK_PARSE_UNSUPPORTED"), ("1-16周(放假)", "WEEK_PARSE_UNSUPPORTED"),
    ("1-16周(停课)", "WEEK_PARSE_UNSUPPORTED"), ("", "WEEK_PARSE_FAILED"),
    ("　", "WEEK_PARSE_FAILED"), ("1,2,…,16", "WEEK_PARSE_FAILED"),
    ("0", "WEEK_PARSE_FAILED"), ("31", "WEEK_PARSE_FAILED"), ("4-1", "WEEK_PARSE_FAILED"),
    ("1,,3", "WEEK_PARSE_FAILED"), ("1~3", "WEEK_PARSE_FAILED"), ("1周,3周", "WEEK_PARSE_FAILED"),
])
def test_c5_weeks_unsupported_and_failed_exact_codes(client, grid_actor, db_session, weeks, code):
    _, headers = grid_actor
    response = _grid_preview(client, headers, rows=[GRID_HEADER, [1, f"合成课\n\n\n{weeks}"]])
    if isinstance(code, list):
        assert response.status_code == 200, response.text
        assert response.json()["records"][0]["weeks"] == code
    else:
        _assert_error(response, code)
        _assert_no_import_writes(db_session)


def test_c5_course_keywords_do_not_imply_week_syntax(client, grid_actor):
    _, headers = grid_actor
    response = _grid_preview(client, headers, rows=[GRID_HEADER, [1, "单周调休放假停课研究\n\n\n1-3周"]])
    assert response.status_code == 200, response.text
    assert response.json()["records"][0]["course_name"] == "单周调休放假停课研究"


@pytest.mark.parametrize("reference", ["B2:C2", "B1:C1", "A2:B2"])
def test_c6_horizontal_merges_rejected_without_writes(client, grid_actor, db_session, reference):
    _, headers = grid_actor
    _assert_error(_grid_preview(client, headers, merges=[reference]), "GRID_MERGE_CROSS_WEEKDAY")
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("reference", ["H2:I2", "I2:J2", "A2:I2", "H1:I1"])
def test_c6_merge_touches_i_even_empty_endpoint_is_column_error(client, grid_actor, db_session, reference):
    _, headers = grid_actor
    _assert_error(_grid_preview(client, headers, merges=[reference]))
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("rows,merges", [
    ([GRID_HEADER, [3, COURSE], [4]], ["B1:B2"]),
    ([GRID_HEADER, [3, COURSE], [4]], ["A2:A3"]),
    ([GRID_HEADER, [3, COURSE], [5]], ["B2:B3"]),
    ([GRID_HEADER, ["3-4", COURSE], [5]], ["B2:B3"]),
])
def test_c6_invalid_vertical_merges(client, grid_actor, db_session, rows, merges):
    _, headers = grid_actor
    _assert_error(_grid_preview(client, headers, rows=rows, merges=merges))
    _assert_no_import_writes(db_session)


def test_c6_overlapping_merges_rejected(client, grid_actor, db_session):
    _, headers = grid_actor

    def overlap(root):
        parent = ET.SubElement(root, f"{{{NS}}}mergeCells", count="2")
        for reference in ["B2:B3", "B3:B4"]:
            ET.SubElement(parent, f"{{{NS}}}mergeCell", ref=reference)

    data = _sheet_transform(_xlsx([GRID_HEADER, [3, COURSE], [4], [5]]), overlap)
    _assert_error(_file_preview(client, headers, data))
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("cell", [
    "数据结构\n教师:张三\n周次:1-3周\n英语\n教师:李四\n周次:1-2周",
    COURSE + "\n英语\n李四\nB202\n1-3周",
])
def test_c6_single_cell_two_complete_courses_has_no_writes(client, grid_actor, db_session, cell):
    _, headers = grid_actor
    _assert_error(_grid_preview(client, headers, rows=[GRID_HEADER, [1, cell]]), "GRID_CELL_MULTI_COURSE")
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("section", ["0", "17", "3-2", "第3节", "三", "3~4", "3—4", "3–4", "第3-4节", "3、4", "3.0", "3−4", "3-3"])
@pytest.mark.parametrize("has_course", [False, True])
def test_c7_invalid_section_shape_both_empty_and_populated(client, grid_actor, db_session, section, has_course):
    _, headers = grid_actor
    _assert_error(_grid_preview(client, headers, rows=[GRID_HEADER, [section, COURSE if has_course else None]]))
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("a", [None, "", "　"])
def test_c7_missing_section_with_course_rejected(client, grid_actor, db_session, a):
    _, headers = grid_actor
    _assert_error(_grid_preview(client, headers, rows=[GRID_HEADER, [a, COURSE]]))
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("rows", [
    [["星期", "节次", "课程"], ["周一", 1, COURSE]],
    [["节次", "周二", "周一", "周三", "周四", "周五", "周六", "周日"], [1, COURSE]],
    [["节次", "周一", "周二", "周三", "周四", "周五", "周六"], [1, COURSE]],
    [GRID_HEADER, [1, COURSE, "", "", "", "", "", "", "I列不允许"]],
    [GRID_HEADER, ["无归属", COURSE]],
    [GRID_HEADER, ["备注3周", COURSE]],
])
def test_c7_header_columns_and_unowned_rows_rejected(client, grid_actor, db_session, rows):
    _, headers = grid_actor
    _assert_error(_grid_preview(client, headers, rows=rows))
    _assert_no_import_writes(db_session)


def test_c7_column_boundary_precedes_horizontal_merge(client, grid_actor, db_session):
    _, headers = grid_actor
    rows = [GRID_HEADER, [1, COURSE, "", "", "", "", "", "", "超界"]]
    _assert_error(_grid_preview(client, headers, rows=rows, merges=["B2:C2"]))
    _assert_no_import_writes(db_session)


def test_c7_empty_columns_stay_at_their_weekday(client, grid_actor):
    _, headers = grid_actor
    response = _grid_preview(client, headers, rows=[GRID_HEADER, ["３－４", "", "", COURSE]])
    assert response.status_code == 200, response.text
    record = response.json()["records"][0]
    assert (record["weekday"], record["section_start"], record["section_end"]) == (3, 3, 4)


@pytest.mark.parametrize("note", ["备注", "说明", "注：第3周调休", "备注：第3周", "说明第3节", "注:2026-11-19", "模板附注"])
def test_c7_note_exception_reachable_and_warned(client, grid_actor, note):
    _, headers = grid_actor
    response = _grid_preview(client, headers, rows=[GRID_HEADER, [1, COURSE], [note]])
    assert response.status_code == 200, response.text
    assert response.json()["record_count"] == 1
    assert response.json()["warnings"]


def test_c7_workbook_total_no_data_and_header_only_sheet_warning(client, grid_actor, db_session):
    _, headers = grid_actor
    _assert_error(_grid_preview(client, headers, sheets=[("空模板", [GRID_HEADER], [])]), "NO_DATA_ROWS")
    _assert_no_import_writes(db_session)
    response = _grid_preview(client, headers, sheets=[
        ("有效表", [GRID_HEADER, [1, COURSE]], []), ("空模板", [GRID_HEADER], []), ("空白表", [], [])
    ])
    assert response.status_code == 200, response.text
    assert response.json()["record_count"] == 1
    assert response.json()["warnings"]
    assert any("空模板" in warning for warning in response.json()["warnings"])


@pytest.mark.parametrize("blank_count,ok", [(9, True), (10, False)])
def test_c7_first_nonempty_header_window(client, grid_actor, blank_count, ok):
    _, headers = grid_actor
    rows = [[] for _ in range(blank_count)] + [GRID_HEADER, [1, COURSE]]
    response = _grid_preview(client, headers, rows=rows)
    if ok:
        assert response.status_code == 200, response.text
        assert response.json()["record_count"] == 1
    else:
        _assert_error(response)


def test_c7_each_nonempty_sheet_needs_its_own_header(client, grid_actor, db_session):
    _, headers = grid_actor
    response = _grid_preview(client, headers, sheets=[
        ("有效", [GRID_HEADER, [1, COURSE]], []), ("无表头", [[2, COURSE]], [])
    ])
    _assert_error(response)
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("source_format,delimiter", [("csv", ","), ("tsv", "\t")])
@pytest.mark.parametrize("carrier", ["raw_text", "multipart"])
def test_c8_csv_tsv_carrier_matrix_with_quoted_multiline_cells(client, grid_actor, source_format, delimiter, carrier):
    _, headers = grid_actor
    text = _text([GRID_HEADER, [2, '含,逗号和"引号"\n教师\n地点\n1,3周']], delimiter)
    if carrier == "raw_text":
        response = client.post(API, headers=headers, json=_meta(source_format, raw_text=text))
    else:
        response = _file_preview(client, headers, text.encode(), source_format=source_format)
    assert response.status_code == 200, response.text
    record = response.json()["records"][0]
    assert record["course_name"] == '含,逗号和"引号"'
    assert record["weeks"] == [1, 3]
    assert (record["weekday"], record["section_start"]) == (1, 2)


@pytest.mark.parametrize("source_format,kind", [("json", "schedule"), ("pdf", "schedule"), ("xlsx", "grades"), ("csv", "grades"), ("tsv", "grades")])
def test_c8_grid_disallowed_format_kind_combinations(client, grid_actor, db_session, source_format, kind):
    _, headers = grid_actor
    _assert_error(client.post(API, headers=headers, json=_meta(source_format, kind=kind)))
    _assert_no_import_writes(db_session)


def test_c8_xlsx_requires_multipart(client, grid_actor):
    _, headers = grid_actor
    response = client.post(API, headers=headers, json=_meta("xlsx"))
    _assert_error(response, "FILE_REQUIRED")


def test_c9_http_guard_external_authority_precedes_grid_parse(client, grid_actor, db_session):
    _, headers = grid_actor

    def external_relationship(payload):
        root = ET.fromstring(payload)
        for relation in root:
            if relation.attrib.get("Type", "").endswith("/worksheet"):
                relation.set("Target", "//external.example.invalid/synthetic.xml")
                break
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    data = _rewrite_zip(_xlsx([["非法表头"]]), {
        "xl/_rels/workbook.xml.rels": external_relationship
    })
    _assert_error(_file_preview(client, headers, data), "XLSX_EXTERNAL_LINK_FORBIDDEN", 400)
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("budget", ["sheets", "rows", "columns", "cell_chars"])
def test_c9_exact_budget_boundary_passes(client, grid_actor, budget):
    _, headers = grid_actor
    data = _xlsx()
    if budget == "sheets":
        data = _xlsx(sheets=[(f"合成{i}", [GRID_HEADER, [1, f"课程{i}\n\n\n1周"]], []) for i in range(10)])
    elif budget == "rows":
        def row_boundary(root):
            parent = root.find(f"{{{NS}}}sheetData")
            row = ET.SubElement(parent, f"{{{NS}}}row", r="5000")
            cell = ET.SubElement(row, f"{{{NS}}}c", r="A5000", t="inlineStr")
            ET.SubElement(ET.SubElement(cell, f"{{{NS}}}is"), f"{{{NS}}}t").text = "备注边界"
        data = _sheet_transform(data, row_boundary)
    elif budget == "columns":
        def column_boundary(root):
            row = root.find(f"{{{NS}}}sheetData/{{{NS}}}row[@r='2']")
            ET.SubElement(row, f"{{{NS}}}c", r="BL2", s="0", t="n")
        data = _sheet_transform(data, column_boundary)
    else:
        data = _xlsx([GRID_HEADER, [1, COURSE], ["备注" + "甲" * 998]])
    response = _file_preview(client, headers, data)
    assert response.status_code == 200, response.text
    assert response.json()["record_count"] == (10 if budget == "sheets" else 1)


@pytest.mark.parametrize("vector,code", [
    ("actual_row", "TOO_MANY_ROWS"), ("actual_column", "TOO_MANY_COLUMNS"),
    ("merge_endpoint", "TOO_MANY_ROWS"), ("cell_chars", "CELL_TOO_LONG"),
    ("sheets", "TOO_MANY_SHEETS"),
])
def test_c9_actual_coordinates_merge_endpoint_and_limits_rejected(client, grid_actor, db_session, vector, code):
    _, headers = grid_actor
    if vector == "sheets":
        data = _xlsx(sheets=[(f"表{i}", [GRID_HEADER], []) for i in range(11)])
    elif vector == "cell_chars":
        data = _xlsx([GRID_HEADER, [1, COURSE], ["备注" + "甲" * 999]])
    else:
        def over_budget(root):
            root.find(f"{{{NS}}}dimension").set("ref", "A1:H2")
            if vector == "merge_endpoint":
                merges = ET.SubElement(root, f"{{{NS}}}mergeCells", count="1")
                ET.SubElement(merges, f"{{{NS}}}mergeCell", ref="B2:B5001")
            elif vector == "actual_row":
                row = ET.SubElement(root.find(f"{{{NS}}}sheetData"), f"{{{NS}}}row", r="5001")
                cell = ET.SubElement(row, f"{{{NS}}}c", r="A5001", t="n")
                ET.SubElement(cell, f"{{{NS}}}v").text = "1"
            else:
                row = root.find(f"{{{NS}}}sheetData/{{{NS}}}row[@r='2']")
                ET.SubElement(row, f"{{{NS}}}c", r="BM2", s="0", t="n")
        data = _sheet_transform(_xlsx(), over_budget)
    _assert_error(_file_preview(client, headers, data), code)
    _assert_no_import_writes(db_session)


def test_c9_merge_expansion_budget_is_workbook_total(client, grid_actor, db_session):
    _, headers = grid_actor
    data = _xlsx(sheets=[("一", [GRID_HEADER, [1, COURSE]], []), ("二", [GRID_HEADER, [1, COURSE]], [])])

    def huge_merges(payload):
        root = ET.fromstring(payload)
        parent = ET.SubElement(root, f"{{{NS}}}mergeCells", count="7")
        for column in "BCDEFGH":
            ET.SubElement(parent, f"{{{NS}}}mergeCell", ref=f"{column}2:{column}5000")
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    data = _rewrite_zip(data, {f"xl/worksheets/sheet{i}.xml": huge_merges for i in (1, 2)})
    _assert_error(_file_preview(client, headers, data), "TOO_MANY_CELLS")
    _assert_no_import_writes(db_session)


def test_c9_underdeclared_dimension_does_not_drop_actual_data_or_sheet(client, grid_actor):
    _, headers = grid_actor
    data = _xlsx(sheets=[("首表", [GRID_HEADER, [1, COURSE]], []), ("谎报维度", [GRID_HEADER, [2, "第二表课程\n\n\n1周"]], [])])
    data = _sheet_transform(data, lambda root: root.find(f"{{{NS}}}dimension").set("ref", "A1"), name="xl/worksheets/sheet2.xml")
    response = _file_preview(client, headers, data)
    assert response.status_code == 200, response.text
    assert response.json()["record_count"] == 2
    assert {r["course_name"] for r in response.json()["records"]} == {"数据结构", "第二表课程"}


@pytest.mark.parametrize("source_format,delimiter", [("csv", ","), ("tsv", "\t")])
def test_c9_text_original_width_counts_trailing_empty_columns(client, grid_actor, source_format, delimiter):
    _, headers = grid_actor
    text = _text([GRID_HEADER, [1, COURSE] + [""] * 63], delimiter)
    response = client.post(API, headers=headers, json=_meta(source_format, raw_text=text))
    _assert_error(response, "TOO_MANY_COLUMNS")


@pytest.mark.parametrize("source_format,delimiter", [("csv", ","), ("tsv", "\t")])
@pytest.mark.parametrize("carrier", ["raw_text", "multipart"])
def test_c9_text_guard_html_precedes_grid_parse(client, grid_actor, db_session, source_format, delimiter, carrier):
    _, headers = grid_actor
    text = "<html><body>synthetic</body></html>"
    if carrier == "raw_text":
        response = client.post(API, headers=headers, json=_meta(source_format, raw_text=text))
    else:
        response = _file_preview(client, headers, text.encode(), source_format=source_format)
    _assert_error(response, "HTML_CONTENT_FORBIDDEN", 400)
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("source_format,delimiter", [("csv", ","), ("tsv", "\t")])
@pytest.mark.parametrize("carrier", ["raw_text", "multipart"])
def test_c9_text_row_budget_rejects_without_truncation(client, grid_actor, db_session, source_format, delimiter, carrier):
    _, headers = grid_actor
    text = _text([GRID_HEADER, [1, COURSE]] + [["备注"] for _ in range(4999)], delimiter)
    if carrier == "raw_text":
        response = client.post(API, headers=headers, json=_meta(source_format, raw_text=text))
    else:
        response = _file_preview(client, headers, text.encode(), source_format=source_format)
    _assert_error(response, "TOO_MANY_ROWS")
    _assert_no_import_writes(db_session)


def test_c9_raw_text_byte_budget_preserved(client, grid_actor, db_session):
    _, headers = grid_actor
    text = "A" * (512 * 1024 + 1)
    response = client.post(API, headers=headers, json=_meta("csv", raw_text=text))
    _assert_error(response, "TEXT_TOO_LARGE", 413)
    _assert_no_import_writes(db_session)


def test_c9_multipart_file_byte_budget_preserved(client, grid_actor, db_session):
    _, headers = grid_actor
    response = _file_preview(client, headers, b"A" * (10 * 1024 * 1024 + 1), source_format="csv")
    _assert_error(response, "FILE_TOO_LARGE", 413)
    _assert_no_import_writes(db_session)


def _with_synthetic_style_cells(data, counts):
    replacements = {}
    for sheet_index, count in enumerate(counts, start=1):
        def add_styles(payload, desired=count):
            root = ET.fromstring(payload)
            parent = root.find(f"{{{NS}}}sheetData")
            actual = sum(len(row.findall(f"{{{NS}}}c")) for row in parent)
            needed = desired - actual
            for row_index in range(3, 5001):
                if not needed:
                    break
                row = ET.SubElement(parent, f"{{{NS}}}row", r=str(row_index))
                for column in "ABCDEFGH":
                    if not needed:
                        break
                    ET.SubElement(row, f"{{{NS}}}c", r=f"{column}{row_index}", s="0", t="n")
                    needed -= 1
            assert needed == 0
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)

        replacements[f"xl/worksheets/sheet{sheet_index}.xml"] = add_styles
    return _rewrite_zip(data, replacements)


def test_c9_material_style_cells_exact_workbook_boundary_passes(client, grid_actor):
    _, headers = grid_actor
    data = _xlsx(sheets=[
        ("样式一", [GRID_HEADER, [1, COURSE]], []),
        ("样式二", [GRID_HEADER, [1, "另课\n\n\n1周"]], []),
    ])
    response = _file_preview(client, headers, _with_synthetic_style_cells(data, [25000, 25000]))
    assert response.status_code == 200, response.text
    assert response.json()["record_count"] == 2


def test_c9_material_style_cells_workbook_total_over_budget(client, grid_actor, db_session):
    _, headers = grid_actor
    data = _xlsx(sheets=[
        ("样式一", [GRID_HEADER, [1, COURSE]], []),
        ("样式二", [GRID_HEADER, [1, "另课\n\n\n1周"]], []),
    ])
    response = _file_preview(client, headers, _with_synthetic_style_cells(data, [25000, 25001]))
    _assert_error(response, "TOO_MANY_CELLS")
    _assert_no_import_writes(db_session)


def test_c9_nonempty_cells_workbook_total_over_budget(client, grid_actor, db_session):
    _, headers = grid_actor
    data = _xlsx(sheets=[("非空一", [GRID_HEADER], []), ("非空二", [GRID_HEADER], [])])
    replacements = {}
    for sheet_index, count in [(1, 25000), (2, 25001)]:
        def fill_cells(payload, desired=count):
            root = ET.fromstring(payload)
            parent = root.find(f"{{{NS}}}sheetData")
            needed = desired - 8
            for row_index in range(2, 5001):
                if not needed:
                    break
                row = ET.SubElement(parent, f"{{{NS}}}row", r=str(row_index))
                for column in "ABCDEFGH":
                    if not needed:
                        break
                    cell = ET.SubElement(row, f"{{{NS}}}c", r=f"{column}{row_index}", t="inlineStr")
                    ET.SubElement(ET.SubElement(cell, f"{{{NS}}}is"), f"{{{NS}}}t").text = "1" if column == "A" else COURSE
                    needed -= 1
            assert needed == 0
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)

        replacements[f"xl/worksheets/sheet{sheet_index}.xml"] = fill_cells
    _assert_error(_file_preview(client, headers, _rewrite_zip(data, replacements)), "TOO_MANY_CELLS")
    _assert_no_import_writes(db_session)


def test_c9_merge_count_budget_rejected_before_application(client, grid_actor, db_session):
    _, headers = grid_actor

    def many_merges(root):
        parent = ET.SubElement(root, f"{{{NS}}}mergeCells", count="50001")
        for _ in range(50001):
            ET.SubElement(parent, f"{{{NS}}}mergeCell", ref="B2:B2")

    data = _sheet_transform(_xlsx(), many_merges)
    _assert_error(_file_preview(client, headers, data), "TOO_MANY_CELLS")
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("vector", ["out_of_order_cell", "out_of_order_row"])
def test_c9_xml_order_cannot_hide_actual_out_of_grid_content(client, grid_actor, db_session, vector):
    _, headers = grid_actor

    def hidden_content(root):
        parent = root.find(f"{{{NS}}}sheetData")
        if vector == "out_of_order_cell":
            row = parent.find(f"{{{NS}}}row[@r='2']")
            cell = ET.Element(f"{{{NS}}}c", r="I2", t="inlineStr")
            ET.SubElement(ET.SubElement(cell, f"{{{NS}}}is"), f"{{{NS}}}t").text = "禁止内容"
            row.insert(1, cell)
        else:
            row = ET.Element(f"{{{NS}}}row", r="3")
            cell = ET.SubElement(row, f"{{{NS}}}c", r="I3", t="inlineStr")
            ET.SubElement(ET.SubElement(cell, f"{{{NS}}}is"), f"{{{NS}}}t").text = "禁止内容"
            parent.insert(1, row)

    _assert_error(_file_preview(client, headers, _sheet_transform(_xlsx(), hidden_content)))
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("reference,code", [
    ("B1:C1", "GRID_MERGE_CROSS_WEEKDAY"),
    ("A1:A2", "VALIDATION_ERROR"), ("B1:B2", "VALIDATION_ERROR"),
])
def test_c6_empty_sheet_merge_is_checked_before_skip(client, grid_actor, db_session, reference, code):
    _, headers = grid_actor
    data = _xlsx(sheets=[("正常表", [GRID_HEADER, [1, COURSE]], []), ("空合并表", [], [reference])])
    _assert_error(_file_preview(client, headers, data), code)
    _assert_no_import_writes(db_session)


def test_c6_label_two_complete_blocks_with_tail_is_still_multi_course(client, grid_actor, db_session):
    _, headers = grid_actor
    cell = "课A\n周次:1周\n课B\n周次:2周\n尾随"
    _assert_error(_grid_preview(client, headers, rows=[GRID_HEADER, [1, cell]]), "GRID_CELL_MULTI_COURSE")
    _assert_no_import_writes(db_session)


def test_c7_formula_in_i_column_is_not_empty(client, grid_actor, db_session):
    _, headers = grid_actor

    def formula(root):
        row = root.find(f"{{{NS}}}sheetData/{{{NS}}}row[@r='2']")
        cell = ET.SubElement(row, f"{{{NS}}}c", r="I2")
        ET.SubElement(cell, f"{{{NS}}}f").text = "1+1"
        ET.SubElement(cell, f"{{{NS}}}v")

    _assert_error(_file_preview(client, headers, _sheet_transform(_xlsx(), formula)))
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("reference,code", [("A1:H5001", "TOO_MANY_ROWS"), ("A1:BM2", "TOO_MANY_COLUMNS")])
def test_c9_hyperlink_materialization_endpoints_budgeted(client, grid_actor, db_session, reference, code):
    _, headers = grid_actor

    def hyperlink(root):
        links = ET.SubElement(root, f"{{{NS}}}hyperlinks")
        ET.SubElement(links, f"{{{NS}}}hyperlink", ref=reference, location="合成课表!A1")

    _assert_error(_file_preview(client, headers, _sheet_transform(_xlsx(), hyperlink)), code)
    _assert_no_import_writes(db_session)


def test_c9_material_cells_and_merge_expansion_share_budget(client, grid_actor, db_session):
    _, headers = grid_actor
    data = _with_synthetic_style_cells(_xlsx(sheets=[
        ("样式一", [GRID_HEADER, [1, COURSE]], []),
        ("样式二", [GRID_HEADER, [1, "另课\n\n\n1周"]], []),
    ]), [25000, 25000])

    def extra_merge(root):
        merges = ET.SubElement(root, f"{{{NS}}}mergeCells", count="1")
        ET.SubElement(merges, f"{{{NS}}}mergeCell", ref="B4999:B5000")

    _assert_error(_file_preview(client, headers, _sheet_transform(data, extra_merge)), "TOO_MANY_CELLS")
    _assert_no_import_writes(db_session)


def test_c4_fixed_first_block_cannot_mix_labels_in_second_block(client, grid_actor, db_session):
    _, headers = grid_actor
    cell = "课A\n张三\nA101\n1周\n课B\n教师:李四\n地点:B202\n2周"
    _assert_error(_grid_preview(client, headers, rows=[GRID_HEADER, [1, cell]]))
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("count,code", [(2, "VALIDATION_ERROR"), (11, "TOO_MANY_SHEETS")])
def test_c9_workbook_sheet_references_budgeted_before_loading(client, grid_actor, db_session, count, code):
    _, headers = grid_actor

    def alias_sheets(payload):
        root = ET.fromstring(payload)
        sheets = root.find(f"{{{NS}}}sheets")
        original = sheets[0]
        for index in range(1, count):
            attributes = dict(original.attrib)
            attributes.update(name=f"重复目标{index}", sheetId=str(index + 1))
            ET.SubElement(sheets, f"{{{NS}}}sheet", **attributes)
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    data = _rewrite_zip(_xlsx(), {"xl/workbook.xml": alias_sheets})
    _assert_error(_file_preview(client, headers, data), code)
    _assert_no_import_writes(db_session)


def test_c9_unknown_row_child_rejected_before_workbook_materialization(client, grid_actor, db_session, monkeypatch):
    _, headers = grid_actor

    def bogus(root):
        row = root.find(f"{{{NS}}}sheetData/{{{NS}}}row[@r='2']")
        cell = ET.SubElement(row, f"{{{NS}}}bogus", r="BM2", t="inlineStr")
        ET.SubElement(ET.SubElement(cell, f"{{{NS}}}is"), f"{{{NS}}}t").text = "越界"

    data = _sheet_transform(_xlsx(), bogus)

    def forbidden_load(*args, **kwargs):
        pytest.fail("invalid row structure reached openpyxl materialization")

    monkeypatch.setattr(openpyxl, "load_workbook", forbidden_load)
    _assert_error(_file_preview(client, headers, data))
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("container,child", [("mergeCells", "mergeCell"), ("hyperlinks", "hyperlink"), ("sheets", "sheet")])
def test_c9_foreign_namespace_cannot_bypass_materialization_precheck(client, grid_actor, db_session, monkeypatch, container, child):
    _, headers = grid_actor

    def foreign(payload):
        root = ET.fromstring(payload)
        parent = root.find(f"{{{NS}}}{container}")
        if parent is None:
            parent = ET.SubElement(root, f"{{{NS}}}{container}")
        attrs = {"ref": "B2:H3"}
        if child == "sheet":
            attrs = dict(parent[0].attrib)
            attrs.update(name="外命名空间", sheetId="2")
        elif child == "hyperlink":
            attrs["location"] = "合成课表!A1"
        ET.SubElement(parent, f"{{urn:synthetic}}{child}", **attrs)
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    part = "xl/workbook.xml" if container == "sheets" else "xl/worksheets/sheet1.xml"
    data = _rewrite_zip(_xlsx(), {part: foreign})

    def forbidden_load(*args, **kwargs):
        pytest.fail("foreign namespace reached openpyxl materialization")

    monkeypatch.setattr(openpyxl, "load_workbook", forbidden_load)
    _assert_error(_file_preview(client, headers, data))
    _assert_no_import_writes(db_session)


def test_c9_foreign_sheet_container_cannot_override_budgeted_sheet_list(client, grid_actor, db_session, monkeypatch):
    _, headers = grid_actor

    def container_alias(payload):
        root = ET.fromstring(payload)
        original = root.find(f"{{{NS}}}sheets")[0]
        alias = ET.SubElement(root, "{urn:synthetic}sheets")
        for index in range(11):
            attrs = dict(original.attrib)
            attrs.update(name=f"容器替换{index}", sheetId=str(index + 2))
            ET.SubElement(alias, f"{{{NS}}}sheet", **attrs)
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    data = _rewrite_zip(_xlsx(), {"xl/workbook.xml": container_alias})

    def forbidden_load(*args, **kwargs):
        pytest.fail("foreign sheet container reached openpyxl materialization")

    monkeypatch.setattr(openpyxl, "load_workbook", forbidden_load)
    _assert_error(_file_preview(client, headers, data))
    _assert_no_import_writes(db_session)


@pytest.mark.parametrize("carrier", ["inline", "shared"])
def test_c9_covered_cell_length_is_budgeted_before_merge_application(client, grid_actor, db_session, monkeypatch, carrier):
    _, headers = grid_actor
    data = _xlsx([GRID_HEADER, [3, COURSE], [4, "甲" * 1001]])

    def merge_after_values(payload):
        root = ET.fromstring(payload)
        if carrier == "shared":
            cell = root.find(f".//{{{NS}}}c[@r='B3']")
            cell.clear()
            cell.set("r", "B3")
            cell.set("t", "s")
            ET.SubElement(cell, f"{{{NS}}}v").text = "0"
        merges = ET.SubElement(root, f"{{{NS}}}mergeCells", count="1")
        ET.SubElement(merges, f"{{{NS}}}mergeCell", ref="B2:B3")
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    replacements = {"xl/worksheets/sheet1.xml": merge_after_values}
    if carrier == "shared":
        def add_type(payload):
            root = ET.fromstring(payload)
            ET.SubElement(root, "{http://schemas.openxmlformats.org/package/2006/content-types}Override",
                          PartName="/xl/sharedStrings.xml",
                          ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml")
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)

        def add_relation(payload):
            root = ET.fromstring(payload)
            ET.SubElement(root, "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship",
                          Id="rIdSyntheticShared", Target="/xl/sharedStrings.xml",
                          Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings")
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)

        replacements.update({"[Content_Types].xml": add_type, "xl/_rels/workbook.xml.rels": add_relation})
    data = _rewrite_zip(data, replacements)
    if carrier == "shared":
        buffer = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as target:
            for name in source.namelist():
                target.writestr(name, source.read(name))
            strings = ET.Element(f"{{{NS}}}sst", count="1", uniqueCount="1")
            ET.SubElement(ET.SubElement(strings, f"{{{NS}}}si"), f"{{{NS}}}t").text = "甲" * 1001
            target.writestr("xl/sharedStrings.xml", ET.tostring(strings, encoding="utf-8", xml_declaration=True))
        data = buffer.getvalue()

    def forbidden_load(*args, **kwargs):
        pytest.fail("overlong covered value reached merge materialization")

    monkeypatch.setattr(openpyxl, "load_workbook", forbidden_load)
    _assert_error(_file_preview(client, headers, data), "CELL_TOO_LONG")
    _assert_no_import_writes(db_session)


def test_c7_arabic_indic_digit_without_courses_is_note_warning(client, grid_actor):
    _, headers = grid_actor
    response = _grid_preview(client, headers, rows=[GRID_HEADER, [1, COURSE], ["\u0663"]])
    assert response.status_code == 200, response.text
    assert response.json()["record_count"] == 1
    assert response.json()["warnings"]
    assert any("\u0663" in warning for warning in response.json()["warnings"])
    assert response.json()["records"][0]["course_name"] == "数据结构"


def test_c7_arabic_indic_digit_with_course_is_unowned_row(client, grid_actor, db_session):
    _, headers = grid_actor
    response = _grid_preview(client, headers, rows=[GRID_HEADER, ["\u0663", COURSE]])
    _assert_error(response, "VALIDATION_ERROR")
    _assert_no_import_writes(db_session)


def test_c7_fullwidth_out_of_range_digit_remains_invalid_section(client, grid_actor, db_session):
    _, headers = grid_actor
    response = _grid_preview(client, headers, rows=[GRID_HEADER, ["\uff11\uff17"]])
    _assert_error(response, "VALIDATION_ERROR")
    _assert_no_import_writes(db_session)


def test_c7_fullwidth_valid_section_without_courses_remains_skipped(client, grid_actor):
    _, headers = grid_actor
    response = _grid_preview(client, headers, rows=[GRID_HEADER, [1, COURSE], ["\uff13"]])
    assert response.status_code == 200, response.text
    assert response.json()["record_count"] == 1
    assert response.json()["records"][0]["section_start"] == 1
    assert response.json()["records"][0]["course_name"] == "数据结构"
