"""B09-2 c2/c3/c4/c5/c11：合成单双周、校区、旧 hash 与隐私契约。"""
from __future__ import annotations

import csv
import hashlib
import io
import json

import pytest
from sqlalchemy import select

from app.auth.service import hash_password
from app.db.models import AcademicImportRecord, CourseMeeting, User


API = "/api/v1/academics/imports"
ORIGIN = "http://127.0.0.1:8000"
TERM = "2025-2026-1"
PASSWORD = "b09-weeks-campus-synthetic-password"
GRID_HEADER = ["节次", "周一", "周二", "周三", "周四", "周五", "周六", "周日"]
TABLE_HEADER = ["课程名称", "星期", "节次", "周次", "教师", "上课地点"]
_MISSING = object()


@pytest.fixture
def campus_actor(client, db_session):
    user = User(
        id=9009,
        username="b09_weeks_campus_synthetic",
        password_hash=hash_password(PASSWORD),
        role="student",
        display_name="合成校区学生",
        department="测试学院",
        grade="2023级",
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(user)
    db_session.commit()
    login = __import__('tests.owner_support', fromlist=['launch_response']).launch_response(client, user.username)
    assert login.status_code == 200, login.text
    return user, {"Origin": ORIGIN, "X-CSRF-Token": login.json()["csrf_token"]}


def _csv(rows):
    buffer = io.StringIO(newline="")
    csv.writer(buffer, lineterminator="\n").writerows(rows)
    return buffer.getvalue()


def _meta(source_format="json", layout="table"):
    return {
        "kind": "schedule",
        "term": TERM,
        "source_profile": "p1_template",
        "source_format": source_format,
        "scope": "partial",
        "layout": layout,
    }


def _record(campus=_MISSING):
    record = {
        "course_name": "B08 table sample",
        "teacher": "Teacher",
        "location": "A101",
        "weekday": 1,
        "section_start": 1,
        "section_end": 2,
        "weeks": [1, 2, 3],
        "term": TERM,
    }
    if campus is not _MISSING:
        record["campus"] = campus
    return record


def _json_preview(client, headers, record):
    return client.post(API, headers=headers, json={**_meta(), "records": [record]})


def _grid_preview(client, headers, cell):
    return client.post(API, headers=headers, json={
        **_meta("csv", "grid"),
        "raw_text": _csv([GRID_HEADER, ["1-2", cell]]),
    })


def _table_preview(client, headers, weeks, *, alias=None, campus=""):
    header = list(TABLE_HEADER)
    row = ["B08 table sample", "1", "1-2", weeks, "Teacher", "A101"]
    if alias is not None:
        header.append(alias)
        row.append(campus)
    return client.post(API, headers=headers, json={
        **_meta("csv"), "raw_text": _csv([header, row]),
    })


def _commit(client, headers, batch, key):
    response = client.post(f"{API}/{batch['batch_id']}/commit", headers=headers, json={
        "expected_revision": batch["base_revision"],
        "preview_hash": batch["preview_hash"],
        "idempotency_key": key,
        "explicit_confirmation": True,
        "scope": batch["scope"],
    })
    assert response.status_code == 200, response.text
    return response


def _error(response, code="VALIDATION_ERROR"):
    assert response.status_code == 422, response.text
    assert response.json()["code"] == code, response.text


def _legacy_hash(source_format):
    """独立 B08 字面向量；不调用当前 schemas/hash 实现。"""
    payload = {
        "user_id": 9009,
        "kind": "schedule",
        "term": "2025-2026-1",
        "scope": "partial",
        "source_profile": "p1_template",
        "source_format": source_format,
        "identity_status": "user_attested",
        "adapter_version": "p1-v1",
        "base_revision": 0,
        "records": [{
            "course_name": "B08 table sample",
            "teacher": "Teacher",
            "location": "A101",
            "weekday": 1,
            "section_start": 1,
            "section_end": 2,
            "weeks": [1, 2, 3],
            "term": "2025-2026-1",
            "record_key": 's|["2025-2026-1","B08 table sample",1,1,"1,2,3"]',
        }],
    }
    return hashlib.sha256(json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()


@pytest.mark.parametrize("weeks,expected", [
    ("1-16(单)", [1, 3, 5, 7, 9, 11, 13, 15]),
    ("1-16(双)", [2, 4, 6, 8, 10, 12, 14, 16]),
    ("1-16(单周)", [1, 3, 5, 7, 9, 11, 13, 15]),
    ("1-16(双周)", [2, 4, 6, 8, 10, 12, 14, 16]),
    ("1-16（单）", [1, 3, 5, 7, 9, 11, 13, 15]),
    ("1-16（双）", [2, 4, 6, 8, 10, 12, 14, 16]),
    ("1-16（单周）", [1, 3, 5, 7, 9, 11, 13, 15]),
    ("1-16（双周）", [2, 4, 6, 8, 10, 12, 14, 16]),
    ("5,1-4(双),1-5(单周),3周", [1, 2, 3, 4, 5]),
])
def test_c2_grid_parity_expands_exact_sorted_weeks(
    client, campus_actor, db_session, weeks, expected
):
    user, headers = campus_actor
    response = _grid_preview(client, headers, f"合成单双周课程\n教师\nA101\n{weeks}")
    assert response.status_code == 200, response.text
    batch = response.json()
    assert batch["records"][0]["weeks"] == expected
    assert batch["record_count"] == 1
    _commit(client, headers, batch, "grid-parity-commit")
    db_session.rollback()
    rows = db_session.scalars(select(CourseMeeting).where(CourseMeeting.user_id == user.id)).all()
    assert len(rows) == 1
    assert rows[0].weeks_csv == ",".join(str(value) for value in expected)
    result = client.get("/api/v1/academics/timetable", params={"term": TERM}, headers=headers)
    assert result.status_code == 200, result.text
    assert result.json()["meetings"][0]["weeks"] == expected


@pytest.mark.parametrize("weeks", ["2-2(单)", "3-3(双)"])
def test_c2_grid_parity_empty_set_fails(client, campus_actor, db_session, weeks):
    _, headers = campus_actor
    _error(_grid_preview(client, headers, f"合成课程\n\n\n{weeks}"), "WEEK_PARSE_FAILED")
    db_session.rollback()
    assert db_session.scalars(select(AcademicImportRecord)).all() == []
    assert db_session.scalars(select(CourseMeeting)).all() == []


@pytest.mark.parametrize("word", ["调休", "放假", "停课"])
def test_c2_grid_parity_keeps_calendar_keywords_unsupported(client, campus_actor, word):
    _, headers = campus_actor
    _error(
        _grid_preview(client, headers, f"合成课程\n\n\n1-16(单)({word})"),
        "WEEK_PARSE_UNSUPPORTED",
    )


@pytest.mark.parametrize("weeks,expected", [
    ("1-16(单)", [1, 3, 5, 7, 9, 11, 13, 15]),
    ("1-16(双)", [2, 4, 6, 8, 10, 12, 14, 16]),
    ("1-16（单）", [1, 3, 5, 7, 9, 11, 13, 15]),
    ("1-16（双）", [2, 4, 6, 8, 10, 12, 14, 16]),
])
def test_c3_table_existing_parity_semantics_unchanged(client, campus_actor, weeks, expected):
    _, headers = campus_actor
    response = _table_preview(client, headers, weeks)
    assert response.status_code == 200, response.text
    assert response.json()["records"][0]["weeks"] == expected


@pytest.mark.parametrize("weeks", ["1-16(单周)", "1-16(双周)"])
def test_c3_table_does_not_gain_grid_only_parity_syntax(client, campus_actor, weeks):
    _, headers = campus_actor
    _error(_table_preview(client, headers, weeks), "INVALID_LAYOUT")


@pytest.mark.parametrize("campus", [_MISSING, None, "", " \t\u3000 "])
def test_c4_campus_none_keeps_exact_legacy_hash(client, campus_actor, campus):
    _, headers = campus_actor
    response = _json_preview(client, headers, _record(campus))
    assert response.status_code == 200, response.text
    assert response.json()["records"][0]["campus"] is None
    assert response.json()["preview_hash"] == _legacy_hash("json")


@pytest.mark.parametrize("alias", [None, "校区", "上课校区"])
def test_c4_table_empty_campus_keeps_exact_b08_csv_hash(client, campus_actor, alias):
    _, headers = campus_actor
    response = _table_preview(client, headers, "1-3", alias=alias, campus="   ")
    assert response.status_code == 200, response.text
    assert response.json()["preview_hash"] == _legacy_hash("csv")
    assert response.json()["records"][0]["campus"] is None


@pytest.mark.parametrize("campus,expected", [(" A校区 ", "A校区"), ("x" * 64, "x" * 64)])
def test_c4_campus_trim_length_and_hash_participation(client, campus_actor, campus, expected):
    _, headers = campus_actor
    response = _json_preview(client, headers, _record(campus))
    assert response.status_code == 200, response.text
    assert response.json()["records"][0]["campus"] == expected
    assert response.json()["preview_hash"] != _legacy_hash("json")
    normalized = _json_preview(client, headers, _record(expected))
    assert normalized.status_code == 200, normalized.text
    assert normalized.json()["preview_hash"] == response.json()["preview_hash"]


@pytest.mark.parametrize("campus", ["x" * 65, True, 42, 1.5, [], {}])
def test_c4_campus_invalid_value_is_validation_error(client, campus_actor, db_session, campus):
    _, headers = campus_actor
    _error(_json_preview(client, headers, _record(campus)))
    db_session.rollback()
    assert db_session.scalars(select(AcademicImportRecord)).all() == []


@pytest.mark.parametrize("alias", ["校区", "上课校区"])
def test_c4_table_campus_aliases_normalize(client, campus_actor, alias):
    _, headers = campus_actor
    response = _table_preview(client, headers, "1-3", alias=alias, campus=" A校区 ")
    assert response.status_code == 200, response.text
    assert response.json()["records"][0]["campus"] == "A校区"


@pytest.mark.parametrize("label,value,expected", [
    ("校区:", " A校区 ", "A校区"),
    ("校区：", " B校区 ", "B校区"),
    ("校区:", "   ", None),
])
def test_c4_grid_optional_campus_label(client, campus_actor, label, value, expected):
    _, headers = campus_actor
    response = _grid_preview(
        client, headers, f"合成课程\n教师:张三\n地点:A101\n{label}{value}\n周次:1-3周"
    )
    assert response.status_code == 200, response.text
    assert response.json()["records"][0]["campus"] == expected
    assert response.json()["records"][0]["weeks"] == [1, 2, 3]


@pytest.mark.parametrize("cell", [
    "合成课程\n张三\nA101\n1-3周",
    "合成课程\n教师:张三\n地点:A101\n周次:1-3周",
])
def test_c4_grid_without_campus_remains_null(client, campus_actor, cell):
    _, headers = campus_actor
    response = _grid_preview(client, headers, cell)
    assert response.status_code == 200, response.text
    assert response.json()["records"][0]["campus"] is None


def test_c5_partial_campus_updates_same_identity_then_omission_clears(
    client, campus_actor, db_session
):
    user, headers = campus_actor
    row_id = None
    record_keys = []
    for index, (campus, expected) in enumerate([
        (_MISSING, None), (" A校区 ", "A校区"), (_MISSING, None),
    ]):
        preview = _json_preview(client, headers, _record(campus))
        assert preview.status_code == 200, preview.text
        batch = preview.json()
        assert batch["base_revision"] == index
        _commit(client, headers, batch, f"campus-partial-{index}")
        db_session.rollback()
        rows = db_session.scalars(select(CourseMeeting).where(CourseMeeting.user_id == user.id)).all()
        assert len(rows) == 1
        assert rows[0].campus == expected
        if row_id is None:
            row_id = rows[0].id
        assert rows[0].id == row_id
        imported = db_session.scalars(select(AcademicImportRecord).where(
            AcademicImportRecord.batch_id == batch["batch_id"]
        )).one()
        record_keys.append(imported.record_key)
    assert record_keys == ['s|["2025-2026-1","B08 table sample",1,1,"1,2,3"]'] * 3
    unique = next(
        constraint for constraint in CourseMeeting.__table__.constraints
        if constraint.name == "uq_course_meeting_identity"
    )
    assert tuple(column.name for column in unique.columns) == (
        "user_id", "term", "course_name", "weekday", "section_start", "weeks_csv",
    )
    result = client.get("/api/v1/academics/timetable", params={"term": TERM}, headers=headers)
    assert result.status_code == 200, result.text
    assert len(result.json()["meetings"]) == 1
    assert result.json()["meetings"][0]["campus"] is None


def test_c11_privacy_export_twelve_keys_and_clear_preserves_removed_contract(
    client, campus_actor
):
    _, headers = campus_actor
    preview = _json_preview(client, headers, _record("A校区"))
    assert preview.status_code == 200, preview.text
    _commit(client, headers, preview.json(), "campus-privacy-commit")
    exported = client.get("/api/v1/privacy/export", headers=headers)
    assert exported.status_code == 200, exported.text
    assert set(exported.json()) == {
        "exported_at", "profile", "plans", "tasks", "focus_sessions", "checkins",
        "personal_documents", "conversations", "messages", "course_meetings", "grade_attempts",
        "academic_import_batches", "track_targets",
        "personal_wiki_pages",
    }
    rows = exported.json()["course_meetings"]
    assert len(rows) == 1
    assert set(rows[0]) == {
        "id", "term", "course_name", "teacher", "location", "campus", "weekday",
        "section_start", "section_end", "weeks_csv", "created_at", "updated_at",
    }
    assert rows[0]["campus"] == "A校区"
    cleared = client.post("/api/v1/privacy/delete-request", headers=headers, json={
        "confirm": True, "scopes": ["academics"],
    })
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["removed"] == {
        "course_meetings": 1, "grade_attempts": 0,
        "academic_import_records": 1, "academic_import_batches": 1,
    }
    assert list(cleared.json()["removed"]) == [
        "course_meetings", "grade_attempts", "academic_import_records", "academic_import_batches",
    ]
    result = client.get("/api/v1/academics/timetable", params={"term": TERM}, headers=headers)
    assert result.status_code == 200, result.text
    assert result.json()["meetings"] == []


@pytest.mark.parametrize("weeks_csv", ["1,bad", "", "1,,3"])
def test_c16_dirty_weeks_csv_returns_field_validation_error(
    client, campus_actor, db_session, weeks_csv
):
    user, headers = campus_actor
    db_session.add(CourseMeeting(
        user_id=user.id, term=TERM, course_name="合成脏周次课程",
        teacher=None, location=None, campus=None, weekday=1,
        section_start=1, section_end=2, weeks_csv=weeks_csv,
        source_batch_id=None,
    ))
    db_session.commit()
    response = client.get("/api/v1/academics/timetable", params={"term": TERM}, headers=headers)
    _error(response)
    assert response.json()["detail"]["field"] == "weeks_csv"
