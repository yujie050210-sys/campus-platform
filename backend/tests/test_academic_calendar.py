"""B09-2 c1/c6/c7/c8: synthetic calendar, migration and timetable evidence.

HTTP tests use conftest's private database; migration tests use tmp_path only.
"""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.academics import service
from app.auth.service import hash_password
from app.db.models import CourseMeeting, User

API = "/api/v1"
ORIGIN = "http://127.0.0.1:8000"
PASSWORD = "b092-calendar-synthetic-password"
TERM = "2026-2027-1"
START = date(2026, 9, 7)
TOTAL_WEEKS = 20
PREVIOUS_REVISION = "0004_academic_import"
HEAD_REVISION = "0015_remove_community"
MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"
NEW_TABLES = {
    "feed_share", "citation_click_log", "eval_candidate",
    "user_notification",
    "retrieval_ticket_use",
    "document_section", "document_cross_ref",
    "academic_term_calendar", "academic_calendar_event", "academic_bell_schedule", "academic_graduation_rule", "track_target", "track_school_rule",
    "school", "user_preference", "user_llm_setting", "sync_op_log",
    "personal_wiki_page", "personal_wiki_source", "wiki_compile_task",
}
OLD_MIGRATION_SHA256 = {
    "0001_baseline.py": "3d2edd94d5e0ed36048f1f3ad71e24a6ad21eb591bf4a8df9f81f5f2229b17dc",
    "0002_transaction_foundation.py": "92460217dfa448728b0d5bc9912b7cd79fded3277be25b98d25460262b38c476",
    "0003_task_planned_start_time.py": "032fd474fe7293a953cc8d0dde2c2b641a533c3cecdd2916bbf1ec96333c757e",
    "0004_academic_import.py": "45782690edda953baac2ab75e0105d9c3614001a600957eed0cf64097474f7e0",
}


def _make_user(db, username="b092_calendar_admin", *, role="admin"):
    user = User(
        username=username, password_hash=hash_password(PASSWORD), role=role,
        display_name=username, department="synthetic", grade="2026",
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(user)
    db.commit()
    return user


def _login(client, username="b092_calendar_admin"):
    from tests.owner_support import login_headers
    return login_headers(client, username)


def _body(**updates):
    body = {
        "start_date": START.isoformat(), "total_weeks": TOTAL_WEEKS,
        "events": [{"date": "2026-10-01", "kind": "holiday", "label": "synthetic holiday"}],
    }
    body.update(updates)
    return body


def _put(client, headers, body=None, *, term=TERM):
    return client.put(
        f"{API}/admin/academics/calendar/{term}",
        json=_body() if body is None else body, headers=headers,
    )


def _assert_validation(response):
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_ERROR", response.text
    assert isinstance(response.json()["detail"], dict)
    assert response.json()["request_id"]


def _calendar_state(db):
    db.expire_all()
    calendars = db.execute(sa.text(
        "SELECT id, term, start_date, total_weeks, created_at, updated_at "
        "FROM academic_term_calendar ORDER BY term"
    )).all()
    events = db.execute(sa.text(
        "SELECT id, term, event_date, kind, label, created_at, updated_at "
        "FROM academic_calendar_event ORDER BY term, event_date"
    )).all()
    return [tuple(row) for row in calendars], [tuple(row) for row in events]


def _migrate(path, target, *, downgrade=False):
    engine = sa.create_engine(f"sqlite:///{path.as_posix()}", future=True)
    try:
        config = Config()
        config.set_main_option("script_location", str(MIGRATIONS_DIR))
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            with connection.begin():
                if downgrade:
                    command.downgrade(config, target)
                else:
                    command.upgrade(config, target)
    finally:
        engine.dispose()


def _business_tables(raw):
    return {
        row[0] for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")
        if not row[0].startswith("sqlite_") and row[0] != "alembic_version"
    }


def test_c1_migration_head_chain_and_old_scripts_are_exact():
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == [HEAD_REVISION]
    assert scripts.get_revision(HEAD_REVISION).down_revision == "0014_m4b_community"
    for name, expected in OLD_MIGRATION_SHA256.items():
        assert hashlib.sha256((MIGRATIONS_DIR / "versions" / name).read_bytes()).hexdigest() == expected


def test_c1_upgrade_preserves_rows_and_downgrade_reverses_structure(tmp_path):
    assert sqlite3.sqlite_version_info >= (3, 35, 0)
    path = tmp_path / "calendar-migration.sqlite3"
    _migrate(path, PREVIOUS_REVISION)
    with closing(sqlite3.connect(path)) as raw:
        old_tables = _business_tables(raw)
        assert len(old_tables) == 31
        old_columns = [row[1] for row in raw.execute('PRAGMA table_info("course_meeting")')]
        assert "campus" not in old_columns
        raw.execute(
            "INSERT INTO user (id, username, password_hash, role, display_name, department, "
            "grade, status, created_at) VALUES "
            "(91, 'calendar_synthetic', 'hash', 'student', 'synthetic', 'synthetic', "
            "'2026', 'active', '2026-09-01 00:00:00')"
        )
        raw.execute(
            "INSERT INTO course_meeting (id, user_id, term, course_name, weekday, "
            "section_start, section_end, weeks_csv, created_at, updated_at) VALUES "
            "(92, 91, '2026-2027-1', 'synthetic course', 1, 1, 2, '1,3', "
            "'2026-09-01 00:00:00', '2026-09-01 00:00:00')"
        )
        raw.commit()
        before = raw.execute("SELECT * FROM course_meeting").fetchall()
    _migrate(path, HEAD_REVISION)
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("SELECT version_num FROM alembic_version").fetchone()[0] == HEAD_REVISION
        assert _business_tables(raw) == (old_tables | NEW_TABLES) - {'feed_share', 'chat_room', 'chat_message', 'chat_report', 'chat_restriction', 'room_event'}
        assert len(_business_tables(raw)) == 45
        columns = {row[1]: row for row in raw.execute('PRAGMA table_info("course_meeting")')}
        assert columns["campus"][2].upper() == "VARCHAR(64)"
        assert columns["campus"][3] == 0
        assert raw.execute("SELECT campus FROM course_meeting").fetchall() == [(None,)]
        projected = ", ".join(f'"{column}"' for column in old_columns)
        assert raw.execute(f"SELECT {projected} FROM course_meeting").fetchall() == before
        identity_columns = []
        for index in raw.execute('PRAGMA index_list("course_meeting")').fetchall():
            if index[2]:
                identity_columns.append(tuple(
                    row[2] for row in raw.execute(f'PRAGMA index_info("{index[1]}")')
                ))
        assert identity_columns == [(
            "user_id", "term", "course_name", "weekday", "section_start", "weeks_csv",
        )]
        raw.execute("UPDATE course_meeting SET campus='synthetic campus' WHERE id=92")
        raw.commit()
    _migrate(path, PREVIOUS_REVISION, downgrade=True)
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("SELECT version_num FROM alembic_version").fetchone()[0] == PREVIOUS_REVISION
        assert _business_tables(raw) == old_tables
        assert len(_business_tables(raw)) == 31
        assert not (_business_tables(raw) & NEW_TABLES)
        assert [row[1] for row in raw.execute('PRAGMA table_info("course_meeting")')] == old_columns
        assert raw.execute("SELECT * FROM course_meeting").fetchall() == before
        assert raw.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize(
    "table, columns, values",
    [
        ("academic_term_calendar", "term,start_date,total_weeks", ("a", "2026-09-07", 0)),
        ("academic_term_calendar", "term,start_date,total_weeks", ("a", "2026-09-07", 31)),
        ("academic_calendar_event", "term,event_date,kind", ("a", "2026-09-07", "makeup")),
        ("academic_bell_schedule", "campus,section_no,start_time,end_time", ("a", 0, "08:00", "08:45")),
        ("academic_bell_schedule", "campus,section_no,start_time,end_time", ("a", 17, "08:00", "08:45")),
    ],
)
def test_c1_new_table_check_constraints(tmp_path, table, columns, values):
    path = tmp_path / "calendar-constraints.sqlite3"
    _migrate(path, HEAD_REVISION)
    with closing(sqlite3.connect(path)) as raw:
        placeholders = ",".join("?" for _ in values)
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute(
                f"INSERT INTO {table} ({columns},created_at,updated_at) "
                f"VALUES ({placeholders},'2026-09-01','2026-09-01')", values,
            )


@pytest.mark.parametrize(
    "table, columns, values",
    [
        ("academic_term_calendar", "term,start_date,total_weeks", ("a", "2026-09-07", 20)),
        ("academic_calendar_event", "term,event_date,kind", ("a", "2026-09-07", "holiday")),
        ("academic_bell_schedule", "campus,section_no,start_time,end_time", ("a", 1, "08:00", "08:45")),
    ],
)
def test_c1_new_table_unique_constraints(tmp_path, table, columns, values):
    path = tmp_path / "calendar-unique.sqlite3"
    _migrate(path, HEAD_REVISION)
    with closing(sqlite3.connect(path)) as raw:
        statement = (
            f"INSERT INTO {table} ({columns},created_at,updated_at) "
            f"VALUES ({','.join('?' for _ in values)},'2026-09-01','2026-09-01')"
        )
        raw.execute(statement, values)
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute(statement, values)


def test_c6_calendar_requires_admin_origin_and_csrf(client, db_session):
    anonymous = _put(client, {"Origin": ORIGIN})
    assert anonymous.status_code == 401, anonymous.text
    assert anonymous.json()["code"] == "UNAUTHORIZED"
    _make_user(db_session, "b092_calendar_student", role="student")
    student_headers = _login(client, "b092_calendar_student")
    forbidden = _put(client, student_headers)
    assert forbidden.status_code == 200, forbidden.text
    authorized_state = _calendar_state(db_session)
    _make_user(db_session)
    admin_headers = _login(client)
    missing_csrf = _put(client, {"Origin": ORIGIN})
    assert missing_csrf.status_code == 403, missing_csrf.text
    assert missing_csrf.json()["code"] == "CSRF_INVALID"
    bad_csrf = _put(client, {"Origin": ORIGIN, "X-CSRF-Token": "invalid"})
    assert bad_csrf.status_code == 403, bad_csrf.text
    assert bad_csrf.json()["code"] == "CSRF_INVALID"
    bad_origin = _put(client, {**admin_headers, "Origin": "https://untrusted.invalid"})
    assert bad_origin.status_code == 403, bad_origin.text
    assert bad_origin.json()["code"] == "ORIGIN_REJECTED"
    assert _calendar_state(db_session) == authorized_state
    accepted = _put(client, admin_headers)
    assert accepted.status_code == 200, accepted.text


@pytest.mark.parametrize(
    "updates",
    [
        {"start_date": "2026-09-08"},
        {"total_weeks": 0},
        {"total_weeks": 31},
        {"events": [{"date": "2026-09-06", "kind": "holiday"}]},
        {"events": [{"date": (START + timedelta(weeks=TOTAL_WEEKS)).isoformat(), "kind": "holiday"}]},
        {"events": [{"date": "2026-10-01", "kind": "holiday"}, {"date": "2026-10-01", "kind": "suspension"}]},
        {"events": [{"date": "2026-10-01", "kind": "makeup"}]},
        {"events": [{"date": "2026-10-01", "kind": "holiday", "label": "x" * 101}]},
    ],
    ids=["not-monday", "zero-weeks", "31-weeks", "event-before", "event-at-exclusive-end", "duplicate-date", "invalid-kind", "long-label"],
)
def test_c6_invalid_calendar_zero_writes_and_preserves_existing(client, db_session, updates):
    _make_user(db_session)
    headers = _login(client)
    accepted = _put(client, headers)
    assert accepted.status_code == 200, accepted.text
    before = _calendar_state(db_session)
    rejected = _put(client, headers, _body(**updates))
    _assert_validation(rejected)
    assert _calendar_state(db_session) == before


@pytest.mark.parametrize("term", ["%20%20", "x" * 33])
def test_c6_invalid_path_term_zero_writes(client, db_session, term):
    _make_user(db_session)
    headers = _login(client)
    response = _put(client, headers, term=term)
    _assert_validation(response)
    assert _calendar_state(db_session) == ([], [])


def test_c6_calendar_replaces_one_term_replay_is_idempotent_and_accepts_boundaries(client, db_session):
    from app.db.models import AcademicCalendarEvent, AcademicTermCalendar

    _make_user(db_session)
    headers = _login(client)
    first = _put(client, headers)
    assert first.status_code == 200, first.text
    assert first.json() == {
        "term": TERM, "start_date": START.isoformat(), "total_weeks": TOTAL_WEEKS, "events": 1,
    }
    other = _put(client, headers, term="other-synthetic-term")
    assert other.status_code == 200, other.text
    replacement = _body(
        start_date="2026-09-14", total_weeks=1,
        events=[
            {"date": "2026-09-14", "kind": "suspension", "label": None},
            {"date": "2026-09-20", "kind": "holiday", "label": "x" * 100},
        ],
    )
    response = _put(client, headers, replacement)
    assert response.status_code == 200, response.text
    assert response.json() == {"term": TERM, "start_date": "2026-09-14", "total_weeks": 1, "events": 2}
    replay = _put(client, headers, replacement)
    assert replay.status_code == 200, replay.text
    assert replay.json() == response.json()
    db_session.expire_all()
    calendars = db_session.scalars(sa.select(AcademicTermCalendar)).all()
    assert len(calendars) == 2
    row = next(row for row in calendars if row.term == TERM)
    assert (row.start_date, row.total_weeks) == (date(2026, 9, 14), 1)
    events = db_session.scalars(sa.select(AcademicCalendarEvent).order_by(AcademicCalendarEvent.event_date)).all()
    assert [(row.event_date, row.kind, row.label) for row in events if row.term == TERM] == [
        (date(2026, 9, 14), "suspension", None), (date(2026, 9, 20), "holiday", "x" * 100),
    ]
    assert [(row.event_date, row.kind) for row in events if row.term == "other-synthetic-term"] == [
        (date(2026, 10, 1), "holiday"),
    ]
    clear = _put(client, headers, _body(events=[]))
    assert clear.status_code == 200, clear.text
    assert clear.json()["events"] == 0
    assert db_session.scalars(sa.select(AcademicCalendarEvent).where(AcademicCalendarEvent.term == TERM)).all() == []


def test_c6_calendar_insert_failure_rolls_back_deleted_events_and_calendar_update(client, db_session):
    _make_user(db_session)
    headers = _login(client)
    first = _put(client, headers)
    assert first.status_code == 200, first.text
    before = _calendar_state(db_session)
    engine = db_session.get_bind()

    def fail_event_insert(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO ACADEMIC_CALENDAR_EVENT"):
            raise RuntimeError("synthetic calendar event insertion failure")

    sa.event.listen(engine, "before_cursor_execute", fail_event_insert)
    try:
        try:
            response = _put(client, headers, _body(
                start_date="2026-09-14", total_weeks=1,
                events=[{"date": "2026-09-15", "kind": "suspension"}],
            ))
        except RuntimeError as exc:
            assert "synthetic calendar event insertion failure" in str(exc)
        else:
            assert response.status_code >= 500, response.text
    finally:
        sa.event.remove(engine, "before_cursor_execute", fail_event_insert)
    db_session.rollback()
    assert _calendar_state(db_session) == before


@pytest.mark.parametrize(
    "offset, expected_week",
    [(0, 1), (TOTAL_WEEKS * 7 - 1, TOTAL_WEEKS), (-1, None), (TOTAL_WEEKS * 7, None)],
    ids=["start-inclusive", "last-day", "day-before-start", "end-exclusive"],
)
def test_c7_current_week_uses_half_open_calendar_interval(client, db_session, monkeypatch, offset, expected_week):
    from app.db.models import AcademicTermCalendar

    _make_user(db_session, "b092_calendar_student", role="student")
    db_session.add(AcademicTermCalendar(term=TERM, start_date=START, total_weeks=TOTAL_WEEKS))
    db_session.commit()
    _login(client, "b092_calendar_student")
    today = START + timedelta(days=offset)
    calls = []

    def local_date(moment=None):
        calls.append(moment)
        return today

    monkeypatch.setattr(service.clock, "local_date", local_date)
    response = client.get(f"{API}/academics/timetable", params={"term": TERM}, headers={"Origin": ORIGIN})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["term_start_date"] == START.isoformat()
    assert body["total_weeks"] == TOTAL_WEEKS
    assert body["current_week"] == expected_week
    assert body["today"] == today.isoformat()
    assert body["weekday"] == today.isoweekday()
    assert calls == [None]


def test_c7_without_calendar_does_not_invent_start_or_current_week(client, db_session, monkeypatch):
    _make_user(db_session, "b092_calendar_student", role="student")
    _login(client, "b092_calendar_student")
    monkeypatch.setattr(service.clock, "local_date", lambda moment=None: START)
    response = client.get(f"{API}/academics/timetable", params={"term": TERM}, headers={"Origin": ORIGIN})
    assert response.status_code == 200, response.text
    assert response.json()["term_start_date"] is None
    assert response.json()["total_weeks"] is None
    assert response.json()["current_week"] is None
    assert response.json()["off_days"] == []


@pytest.mark.parametrize("today", [START, START + timedelta(weeks=5)])
def test_c8_off_days_include_current_and_other_weeks_without_remapping_meetings(client, db_session, monkeypatch, today):
    from app.db.models import AcademicCalendarEvent, AcademicTermCalendar

    user = _make_user(db_session, "b092_calendar_student", role="student")
    db_session.add(AcademicTermCalendar(term=TERM, start_date=START, total_weeks=TOTAL_WEEKS))
    db_session.add_all([
        AcademicCalendarEvent(term=TERM, event_date=START, kind="suspension", label=None),
        AcademicCalendarEvent(term=TERM, event_date=START + timedelta(weeks=5), kind="holiday", label="synthetic"),
        AcademicCalendarEvent(term="other-term", event_date=START, kind="holiday", label="excluded"),
        CourseMeeting(
            user_id=user.id, term=TERM, course_name="synthetic course", weekday=1,
            section_start=1, section_end=2, weeks_csv="1,6", teacher=None, location=None,
        ),
    ])
    db_session.commit()
    _login(client, "b092_calendar_student")
    monkeypatch.setattr(service.clock, "local_date", lambda moment=None: today)
    response = client.get(f"{API}/academics/timetable", params={"term": TERM}, headers={"Origin": ORIGIN})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["today"] == today.isoformat()
    assert body["weekday"] == today.isoweekday()
    assert sorted(body["off_days"], key=lambda row: row["date"]) == [
        {"date": START.isoformat(), "weekday": START.isoweekday(), "kind": "suspension", "label": None},
        {"date": (START + timedelta(weeks=5)).isoformat(), "weekday": (START + timedelta(weeks=5)).isoweekday(), "kind": "holiday", "label": "synthetic"},
    ]
    assert len(body["meetings"]) == 1
    assert body["meetings"][0]["weekday"] == 1
    assert body["meetings"][0]["weeks"] == [1, 6]


def test_c8_without_calendar_ignores_stray_events(client, db_session):
    from app.db.models import AcademicCalendarEvent

    _make_user(db_session, "b092_calendar_student", role="student")
    db_session.add(AcademicCalendarEvent(term=TERM, event_date=START, kind="holiday", label=None))
    db_session.commit()
    _login(client, "b092_calendar_student")
    response = client.get(f"{API}/academics/timetable", params={"term": TERM}, headers={"Origin": ORIGIN})
    assert response.status_code == 200, response.text
    assert response.json()["off_days"] == []
    assert response.json()["term_start_date"] is None
    assert response.json()["total_weeks"] is None
    assert response.json()["current_week"] is None
