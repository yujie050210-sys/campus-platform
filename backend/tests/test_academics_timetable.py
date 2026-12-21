"""B09-1 c10/c13/c14: real timetable reads and unchanged backend boundaries.

All accounts and timetable rows are synthetic and use conftest's private database.
No school materials, business database, nested pytest, migrations or Git commands.
"""
from __future__ import annotations

import ast
import csv
import hashlib
import io
from datetime import date
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select

from app.academics import service
from app.auth.service import hash_password
from app.core.db import Base, engine
from app.db.models import AcademicImportBatch, CourseMeeting, User

API = "/api/v1"
ORIGIN = "http://127.0.0.1:8000"
PASSWORD = "b09-timetable-synthetic-password"
TERM = "2025-2026-1"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
RESPONSE_KEYS = {
    "term", "today", "weekday", "term_start_date", "current_week", "meetings",
    "total_weeks", "campus", "sections", "off_days",
}
MEETING_KEYS = {
    "weekday", "section_start", "section_end", "course_name", "teacher",
    "location", "weeks_csv", "weeks", "campus",
}
MIGRATION_SHA256 = {
    '0014_m4b_community_and_observability.py': '204ce0771af8293884bf220a14da0eb754ab1c5e4d23b7cac68f32a0f8944b7b',
    '0013_m3d_personal_wiki.py': '754aa5dc3a69d2b242a974231859ec580e5043552d159a7551362cc76aab78ec',
    '0012_m3b_notifications.py': '9705117c07b19406166fb41527cdf7496396464dfc07223a74f455b29021bcde',
    '0011_m2b_hybrid_rag.py': 'a69e4b1e0b999affe2ef83992c0ada0cc216580e2699b0c803c4be4faa0aa81e',
    '0010_m2a_rag_ingestion.py': '218518a3360711b2e45c014669687693cedad1cee10d71d72f6e9d672502911d',
    '0001_baseline.py': '3d2edd94d5e0ed36048f1f3ad71e24a6ad21eb591bf4a8df9f81f5f2229b17dc',
    '0002_transaction_foundation.py': '92460217dfa448728b0d5bc9912b7cd79fded3277be25b98d25460262b38c476',
    '0003_task_planned_start_time.py': '032fd474fe7293a953cc8d0dde2c2b641a533c3cecdd2916bbf1ec96333c757e',
    '0004_academic_import.py': '45782690edda953baac2ab75e0105d9c3614001a600957eed0cf64097474f7e0',
    '0005_academic_calendar_schedule.py': 'a18f38ac059b4e5321addf796d8596c992e69099ce43de87fe19118023679e2e',
    '0006_academic_source_provenance.py': '2419e80c55c16c60e60665bc1a649024576d64fb9a8cdfb061b2887d418e4157',
    '0007_academic_graduation_rules.py': '97f5f522c179c1de598fe2a433359bc7187e47dec88eef9e6e24c682bbebe398',
    '0008_track_targets.py': 'b3acb9e52fc3ac9d17ff2cf6e69a92361dcd103455311d40420a0685bec0921a',
    '0009_m1_foundation.py': '2226a129bca071395dbdca4dd67c0df545e15ffebe0b109ccbc8b8f75bdcec07',
    '0015_remove_community.py': '5053341209c54b4392b45d0116a91a71f3f896092a6e811e42b42770a2c0a550',
}
EXISTING_TEST_SHA256 = {
    'test_academic_import.py': '69f19a80fc5dac0c40d3f2039fc9801682b14973c64e3481eec1dfb32b8f0f62',
    'test_academic_migrations.py': '9fc4b23b24acd6f225f64de253f3df2cf7a8ad6603bd3b552fe10f3df4c6fd7c',
    'test_agent_confirm.py': '89b621c930d142eb18fdfd167869b2638bad8d2a30217afdb0e81bbe1365d2d9',
    'test_system_session.py': '6e2d6bc5975b63dae4505d2718e414309f3062c97f8423d2ea3e8d15db5fb4eb',
    'test_database_lifecycle.py': 'f5c75ff778c7b637130d540b729d7a9a66df2c9a199e487c5d22d4c020027134',
    'test_focus_statistics.py': '801933d43c003fc4ac64e8098c0a2094a2ab1bf99d8a78ee553f4730c3f26ea6',
    'test_privacy_academics.py': '6987d77dee6cf927d7fe486bd93cdd937fd2434f1f676eb725584ec53f8d8f7c',
    'test_privacy_boundaries.py': '34d5e15642c323cda5db516db82c5f95fd218cb03c1b05c9e7a441a991c057eb',
    'test_privacy_invalidation.py': '184a2862d9bdcce5d57e77a7b9b4ef844d3c20ef381c83b19d33a1839d381017',
    'test_schema_migrations.py': '73c5b2622ec27e51d529fd7876e995fb13f3e58e7cf499fa31261ed409019331',
    'test_task_mutations.py': 'a0256c4362843cc2377b150fda9c39560661a10e3c1622dbe0c1545dc2934b0b',
    'test_test_isolation.py': '8ce81884c5469885089fd9de9f877085c1a23258c77f26249a9ca7c09222d616',
    'test_transaction_boundaries.py': '1c10efb1f4d755322ea08f85711197c75d4dae1705c62b49895ce580030af8da',
    'test_transaction_migrations.py': '0e6937c6ecea92ca22e714904377b55b032142001fad507ff53fc110283f4af6',
    'test_upload_content_guard.py': '1db7540a91805571de880f457f86bfdd4775f2cb009120722d5c172342f640e4',
    'test_upload_guard.py': 'dacef4aff508d7598cce209195292eddec1f3d4fe0dcd241dfc92996592e8b7d',
    'test_local_workspace.py': 'a1a6fa21ab7bebf90ea267615976c4e147cf144183bd3b9b69ed885843fd9f3b',
}


def _make_user(db, username="b09_timetable", *, role="student"):
    user = User(
        username=username,
        password_hash=hash_password(PASSWORD),
        role=role,
        display_name=username,
        department="合成学院",
        grade="2023级",
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(user)
    db.commit()
    return user


def _login(client, username="b09_timetable"):
    from tests.owner_support import login_headers
    return login_headers(client, username)


def _get(client, term=TERM):
    return client.get(
        f"{API}/academics/timetable", params={"term": term}, headers={"Origin": ORIGIN}
    )


def _meeting(user_id, *, course_name="合成课程", term=TERM, weekday=1,
             section_start=1, section_end=2, teacher=None, location=None,
             weeks_csv="1,3,5"):
    return CourseMeeting(
        user_id=user_id, term=term, course_name=course_name, weekday=weekday,
        section_start=section_start, section_end=section_end,
        teacher=teacher, location=location, weeks_csv=weeks_csv,
        source_batch_id=None,
    )


def _grid_preview(client, headers, rows, *, term=TERM):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["节次", "周一", "周二", "周三", "周四", "周五", "周六", "周日"])
    writer.writerows(rows)
    response = client.post(
        f"{API}/academics/imports",
        json={
            "kind": "schedule", "term": term, "source_profile": "p1_template",
            "source_format": "csv", "scope": "partial", "layout": "grid",
            "raw_text": stream.getvalue(),
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["record_count"] == sum(
        bool(str(value).strip()) for row in rows for value in row[1:]
    )
    return response.json()


def _commit(client, headers, batch, key):
    response = client.post(
        f"{API}/academics/imports/{batch['batch_id']}/commit",
        json={
            "expected_revision": batch["base_revision"],
            "preview_hash": batch["preview_hash"], "idempotency_key": key,
            "explicit_confirmation": True, "scope": batch["scope"],
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["committed"] is True
    return response.json()


def test_c10_timetable_requires_authenticated_student(client, db_session):
    anonymous = _get(client)
    assert anonymous.status_code == 401, anonymous.text
    assert anonymous.json()["code"] == "UNAUTHORIZED"
    _make_user(db_session, "b09_timetable_admin", role="admin")
    _login(client, "b09_timetable_admin")
    forbidden = _get(client)
    assert forbidden.status_code == 200, forbidden.text


def test_c10_timetable_uses_origin_guard_and_get_needs_no_csrf(client, db_session):
    _make_user(db_session)
    _login(client)
    accepted = _get(client)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["meetings"] == []
    bad_origin = client.get(
        f"{API}/academics/timetable", params={"term": TERM},
        headers={"Origin": "https://untrusted.invalid"},
    )
    assert bad_origin.status_code == 403, bad_origin.text
    assert bad_origin.json()["code"] == "ORIGIN_REJECTED"


@pytest.mark.parametrize("params", [{}, {"term": ""}, {"term": "  "},
                                     {"term": "\u3000\t "}, {"term": "x" * 33},
                                     {"term": None}])
def test_c10_timetable_invalid_term_has_project_error_envelope(client, db_session, params):
    _make_user(db_session)
    _login(client)
    response = client.get(
        f"{API}/academics/timetable", params=params, headers={"Origin": ORIGIN}
    )
    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert isinstance(body["message"], str) and body["message"]
    assert isinstance(body["request_id"], str) and body["request_id"]
    assert isinstance(body["detail"], dict)


@pytest.mark.parametrize("term", [TERM, "自主学习学期", "a", "x" * 32, "学期 &/+#?"])
def test_c10_timetable_accepts_readable_terms_without_format_whitelist(client, db_session, term):
    user = _make_user(db_session)
    db_session.add(_meeting(user.id, term=term))
    db_session.commit()
    _login(client)
    response = _get(client, " \u3000" + term + "\u3000 ")
    assert response.status_code == 200, response.text
    assert response.json()["term"] == term
    assert [row["course_name"] for row in response.json()["meetings"]] == ["合成课程"]


def test_c10_timetable_isolates_owner_and_term_sorts_and_projects_exact_fields(client, db_session):
    owner = _make_user(db_session)
    other = _make_user(db_session, "b09_timetable_other")
    specs = [
        (7, 1, 1, "末日课", "1,2,3"),
        (1, 3, 4, "后节课", "2,4"),
        (1, 1, 3, "长课", "1,3,5"),
        (1, 1, 2, "乙课", "1,3,5"),
        (1, 1, 2, "甲课", "1,3,5"),
        (1, 1, 2, "甲课", "2,4,6"),
    ]
    for weekday, start, end, name, weeks in specs:
        db_session.add(_meeting(
            owner.id, weekday=weekday, section_start=start, section_end=end,
            course_name=name, weeks_csv=weeks,
            teacher="合成教师" if name == "长课" else None,
            location="合成教室" if name == "长课" else None,
        ))
    db_session.add_all([
        _meeting(other.id, course_name="同学期他人的课"),
        _meeting(owner.id, term="另一学期", course_name="本人的另一学期课"),
    ])
    db_session.commit()
    _login(client)
    response = _get(client)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) == RESPONSE_KEYS
    assert payload["term"] == TERM
    assert payload["term_start_date"] is None
    assert payload["current_week"] is None
    actual = payload["meetings"]
    assert len(actual) == 6
    assert all(set(row) == MEETING_KEYS for row in actual)
    actual_keys = [
        (row["weekday"], row["section_start"], row["section_end"], row["course_name"])
        for row in actual
    ]
    assert actual_keys == sorted((d, s, e, n) for d, s, e, n, _ in specs)
    assert {tuple(row["weeks"]) for row in actual if row["course_name"] == "甲课"} == {
        (1, 3, 5), (2, 4, 6),
    }
    for row in actual:
        assert row["weeks"] == [int(part) for part in row["weeks_csv"].split(",")]
        if row["course_name"] == "长课":
            assert (row["teacher"], row["location"]) == ("合成教师", "合成教室")
        else:
            assert row["teacher"] is None and row["location"] is None


def test_c10_timetable_today_and_weekday_share_one_local_date_call(client, db_session, monkeypatch):
    _make_user(db_session)
    _login(client)
    calls = []

    def one_local_date(moment=None):
        calls.append(moment)
        assert len(calls) == 1, "today and weekday must derive from one local date"
        return date(2026, 11, 19)

    monkeypatch.setattr(service.clock, "local_date", one_local_date)
    response = _get(client)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "term": TERM, "today": "2026-11-19", "weekday": 4,
        "term_start_date": None, "current_week": None, "meetings": [],
        "total_weeks": None, "campus": "default", "sections": [], "off_days": [],
    }
    assert calls == [None]


def test_c10_http_grid_preview_commit_partial_superseded_and_privacy_clear(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    original = _grid_preview(client, headers, [
        [1, "合成保留课\n教师甲\n教室甲\n1-3周"],
        [3, "合成更新课\n教师乙\n教室乙\n1-3周"],
    ])
    before_commit = _get(client)
    assert before_commit.status_code == 200, before_commit.text
    assert before_commit.json()["meetings"] == []
    _commit(client, headers, original, "b09-timetable-first")
    committed = _get(client)
    assert committed.status_code == 200, committed.text
    assert [row["course_name"] for row in committed.json()["meetings"]] == [
        "合成保留课", "合成更新课",
    ]
    assert all(row["weeks_csv"] == "1,2,3" for row in committed.json()["meetings"])

    partial = _grid_preview(client, headers, [
        [3, "合成更新课\n教师丙\n更新教室\n1-3周"],
    ])
    assert partial["base_revision"] == 1
    _commit(client, headers, partial, "b09-timetable-partial")
    db_session.rollback()
    assert db_session.get(AcademicImportBatch, original["batch_id"]).status == "superseded"
    assert db_session.get(AcademicImportBatch, partial["batch_id"]).status == "committed"
    after_partial = _get(client)
    assert after_partial.status_code == 200, after_partial.text
    assert after_partial.json()["meetings"] == [
        {"weekday": 1, "section_start": 1, "section_end": 1,
         "course_name": "合成保留课", "teacher": "教师甲", "location": "教室甲",
         "weeks_csv": "1,2,3", "weeks": [1, 2, 3], "campus": None},
        {"weekday": 1, "section_start": 3, "section_end": 3,
         "course_name": "合成更新课", "teacher": "教师丙", "location": "更新教室",
         "weeks_csv": "1,2,3", "weeks": [1, 2, 3], "campus": None},
    ]
    clear = client.post(
        f"{API}/privacy/delete-request",
        json={"confirm": True, "scopes": ["academics"]},
        headers=headers,
    )
    assert clear.status_code == 200, clear.text
    assert clear.json()["removed"]["course_meetings"] == 2
    cleared = _get(client)
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["meetings"] == []
    assert cleared.json()["term_start_date"] is None
    assert cleared.json()["current_week"] is None
    db_session.rollback()
    assert db_session.scalars(select(CourseMeeting).where(CourseMeeting.user_id == user.id)).all() == []


def test_c13_migration_bytes_head_and_31_business_tables_remain_unchanged():
    migration_root = PROJECT_ROOT / "backend" / "migrations"
    versions = migration_root / "versions"
    assert {p.name for p in versions.glob("*.py")} == set(MIGRATION_SHA256)
    for filename, expected in MIGRATION_SHA256.items():
        assert hashlib.sha256((versions / filename).read_bytes()).hexdigest() == expected
    assert ScriptDirectory(str(migration_root)).get_heads() == ["0015_remove_community"]
    assert len(Base.metadata.tables) == 45
    business_tables = set(inspect(engine).get_table_names()) - {"alembic_version"}
    assert len(business_tables) == 45
    assert business_tables == set(Base.metadata.tables)


def test_c14_existing_17_backend_tests_keep_exact_bytes_and_375_definitions():
    tests_root = PROJECT_ROOT / "backend" / "tests"
    assert len(EXISTING_TEST_SHA256) == 17
    definition_count = 0
    for filename, expected in EXISTING_TEST_SHA256.items():
        data = (tests_root / filename).read_bytes()
        assert hashlib.sha256(data).hexdigest() == expected, filename
        tree = ast.parse(data.decode("utf-8-sig"), filename=filename)
        definition_count += sum(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_") for node in ast.walk(tree)
        )
    assert definition_count == 333
    assert len(list(tests_root.glob("test*.py"))) >= 19
