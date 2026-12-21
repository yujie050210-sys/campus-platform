"""B09-2 c9/c10: synthetic bell schedules and timetable campus selection.

All requests use conftest's private database and synthetic accounts/configuration.
"""
from __future__ import annotations

from urllib.parse import quote

import pytest
from sqlalchemy import select

from app.auth.service import hash_password
from app.db.models import CourseMeeting, User


API = "/api/v1"
ORIGIN = "http://127.0.0.1:8000"
PASSWORD = "b09-bell-synthetic-password"
TERM = "2026-2027-1"
TIMETABLE_KEYS = {
    "term", "today", "weekday", "term_start_date", "total_weeks",
    "current_week", "campus", "sections", "off_days", "meetings",
}
MEETING_KEYS = {
    "weekday", "section_start", "section_end", "course_name", "teacher",
    "location", "campus", "weeks_csv", "weeks",
}


def _user(db, username, *, role="student"):
    user = User(
        username=username, password_hash=hash_password(PASSWORD), role=role,
        display_name=username, department="合成学院", grade="2023级",
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(user)
    db.commit()
    return user


def _login(client, username):
    from tests.owner_support import login_headers
    return login_headers(client, username)


def _admin(client, db):
    _user(db, "b09_bell_admin", role="admin")
    return _login(client, "b09_bell_admin")


def _section(number=1, start="08:00", end="08:45"):
    return {"section_no": number, "start_time": start, "end_time": end}


def _put(client, headers, campus="default", sections=None):
    return client.put(
        f"{API}/admin/academics/bell-schedules/{quote(campus, safe='')}",
        json={"sections": [_section()] if sections is None else sections},
        headers=headers,
    )


def _get(client, campus=None, *, extra_params=None):
    params = [("term", TERM)]
    if campus is not None:
        params.append(("campus", campus))
    if extra_params:
        params.extend(extra_params)
    return client.get(
        f"{API}/academics/timetable", params=params,
        headers={"Origin": ORIGIN},
    )


def _assert_validation(response):
    assert response.status_code == 422, response.text
    body = response.json()
    assert set(body) == {"code", "message", "request_id", "detail"}
    assert body["code"] == "VALIDATION_ERROR"
    assert isinstance(body["message"], str) and body["message"]
    assert isinstance(body["request_id"], str) and body["request_id"]
    assert isinstance(body["detail"], dict)


def _stored(db, campus=None):
    from app.db.models import AcademicBellSchedule

    db.expire_all()
    query = select(AcademicBellSchedule).order_by(
        AcademicBellSchedule.campus, AcademicBellSchedule.section_no,
    )
    if campus is not None:
        query = query.where(AcademicBellSchedule.campus == campus)
    return [
        (row.campus, row.section_no, row.start_time, row.end_time)
        for row in db.scalars(query).all()
    ]


def test_c9_bell_put_requires_authenticated_admin(client, db_session):
    anonymous = _put(client, {"Origin": ORIGIN})
    assert anonymous.status_code == 401, anonymous.text
    assert anonymous.json()["code"] == "UNAUTHORIZED"
    _user(db_session, "b09_bell_student")
    headers = _login(client, "b09_bell_student")
    student = _put(client, headers)
    assert student.status_code == 200, student.text
    assert len(_stored(db_session)) == 1


@pytest.mark.parametrize("mode,code", [
    ("missing_csrf", "CSRF_INVALID"),
    ("wrong_csrf", "CSRF_INVALID"),
    ("bad_origin", "ORIGIN_REJECTED"),
])
def test_c9_bell_put_preserves_csrf_and_origin_guards(
    client, db_session, mode, code,
):
    headers = _admin(client, db_session)
    if mode == "missing_csrf":
        headers.pop("X-CSRF-Token")
    elif mode == "wrong_csrf":
        headers["X-CSRF-Token"] = "incorrect-token"
    else:
        headers["Origin"] = "https://untrusted.invalid"
    response = _put(client, headers)
    assert response.status_code == 403, response.text
    assert response.json()["code"] == code
    assert _stored(db_session) == []


def test_c9_campus_selection_fallback_clear_and_exact_projection(client, db_session):
    headers = _admin(client, db_session)
    default = [_section(3, "10:00", "10:45"), _section()]
    campus = [_section(2, "09:00", "09:50"), _section(1, "08:00", "08:50")]
    for name, sections in [("default", default), ("A校区", campus)]:
        response = _put(client, headers, name, sections)
        assert response.status_code == 200, response.text
        assert response.json() == {"campus": name, "sections": 2}

    _user(db_session, "b09_bell_reader")
    _login(client, "b09_bell_reader")
    selected = _get(client, "A校区")
    assert selected.status_code == 200, selected.text
    body = selected.json()
    assert set(body) == TIMETABLE_KEYS
    assert body["term"] == TERM
    assert body["campus"] == "A校区"
    assert body["sections"] == sorted(campus, key=lambda row: row["section_no"])
    assert body["term_start_date"] is None
    assert body["total_weeks"] is None
    assert body["current_week"] is None
    assert body["off_days"] == []
    assert body["meetings"] == []
    for name in [None, "未配置校区"]:
        fallback = _get(client, name)
        assert fallback.status_code == 200, fallback.text
        assert fallback.json()["campus"] == "default"
        assert fallback.json()["sections"] == sorted(
            default, key=lambda row: row["section_no"],
        )

    headers = _login(client, "b09_bell_admin")
    cleared = _put(client, headers, "A校区", [])
    assert cleared.status_code == 200, cleared.text
    assert cleared.json() == {"campus": "A校区", "sections": 0}
    assert _stored(db_session, "A校区") == []
    _login(client, "b09_bell_reader")
    fallback = _get(client, "A校区")
    assert fallback.status_code == 200, fallback.text
    assert fallback.json()["campus"] == "default"
    assert fallback.json()["sections"] == sorted(
        default, key=lambda row: row["section_no"],
    )
    headers = _login(client, "b09_bell_admin")
    cleared = _put(client, headers, "default", [])
    assert cleared.status_code == 200, cleared.text
    assert cleared.json() == {"campus": "default", "sections": 0}
    _login(client, "b09_bell_reader")
    empty = _get(client, "A校区")
    assert empty.status_code == 200, empty.text
    assert empty.json()["campus"] == "default"
    assert empty.json()["sections"] == []


def test_c9_unconfigured_bells_have_no_invented_times(client, db_session):
    _user(db_session, "b09_bell_reader")
    _login(client, "b09_bell_reader")
    response = _get(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == TIMETABLE_KEYS
    assert body["campus"] == "default"
    assert body["sections"] == []


def test_c9_bell_replacement_is_campus_scoped_and_replay_is_idempotent(
    client, db_session,
):
    headers = _admin(client, db_session)
    initial = [_section(1), _section(2, "09:00", "09:45")]
    other = [_section(16, "22:00", "23:59")]
    assert _put(client, headers, "A校区", initial).status_code == 200
    assert _put(client, headers, "B校区", other).status_code == 200
    replacement = [_section(3, "10:00", "10:50")]
    for _ in range(2):
        response = _put(client, headers, "A校区", replacement)
        assert response.status_code == 200, response.text
        assert response.json() == {"campus": "A校区", "sections": 1}
        assert _stored(db_session) == [
            ("A校区", 3, "10:00", "10:50"),
            ("B校区", 16, "22:00", "23:59"),
        ]


@pytest.mark.parametrize("sections", [
    [_section(0)], [_section(17)], [_section(True)], [_section(1.5)],
    [_section("1")], [_section(1), _section(1, "09:00", "09:45")],
    [_section(1, "8:00", "08:45")],
    [_section(1, "08:00", "8:45")],
    [_section(1, "24:00", "24:45")],
    [_section(1, "08:60", "09:45")],
    [_section(1, "-1:00", "08:45")],
    [_section(1, "08:00:00", "08:45")],
    [_section(1, "08:00", "08:00")],
    [_section(1, "09:00", "08:45")],
    [_section(1, None, "08:45")],
    [_section(1, "08:00", 845)],
    [_section(1, "08:00", "08:45"), _section(2, "09:00", "09:00")],
    None, {}, "invalid", [None],
])
def test_c9_invalid_bell_payload_is_atomic_and_preserves_prior_configuration(
    client, db_session, sections,
):
    headers = _admin(client, db_session)
    initial = _put(client, headers)
    assert initial.status_code == 200, initial.text
    response = client.put(
        f"{API}/admin/academics/bell-schedules/default",
        json={"sections": sections}, headers=headers,
    )
    _assert_validation(response)
    assert _stored(db_session) == [("default", 1, "08:00", "08:45")]


@pytest.mark.parametrize("campus", [" ", "\u3000\t ", "x" * 65])
def test_c9_bell_path_campus_validation_writes_nothing(client, db_session, campus):
    headers = _admin(client, db_session)
    response = _put(client, headers, campus)
    _assert_validation(response)
    assert _stored(db_session) == []


def test_c9_bell_path_campus_is_trimmed_and_supports_64_characters(client, db_session):
    headers = _admin(client, db_session)
    name = "校" * 64
    response = _put(client, headers, f"  {name}  ")
    assert response.status_code == 200, response.text
    assert response.json() == {"campus": name, "sections": 1}
    assert _stored(db_session) == [(name, 1, "08:00", "08:45")]


@pytest.mark.parametrize("campus", ["", " ", "\u3000\t ", "x" * 65])
def test_c10_get_rejects_empty_and_overlong_campus(client, db_session, campus):
    _user(db_session, "b09_bell_reader")
    _login(client, "b09_bell_reader")
    _assert_validation(_get(client, campus))


@pytest.mark.parametrize("values", [("a", "b"), ("a", "a"), ("", "a")])
def test_c10_get_rejects_every_repeated_campus_parameter(client, db_session, values):
    _user(db_session, "b09_bell_reader")
    _login(client, "b09_bell_reader")
    response = _get(client, extra_params=[("campus", value) for value in values])
    _assert_validation(response)


def test_c10_get_trims_campus_accepts_64_and_unknown_falls_back(client, db_session):
    headers = _admin(client, db_session)
    name = "校" * 64
    configured = [_section(16, "00:00", "23:59")]
    assert _put(client, headers, name, configured).status_code == 200
    assert _put(client, headers, "default", [_section()]).status_code == 200
    _user(db_session, "b09_bell_reader")
    _login(client, "b09_bell_reader")
    response = _get(client, f"  {name}  ")
    assert response.status_code == 200, response.text
    assert response.json()["campus"] == name
    assert response.json()["sections"] == configured
    fallback = _get(client, "unknown-campus")
    assert fallback.status_code == 200, fallback.text
    assert fallback.json()["campus"] == "default"
    assert fallback.json()["sections"] == [_section()]


def test_c9_requested_bell_campus_does_not_filter_meetings(client, db_session):
    headers = _admin(client, db_session)
    configured = [_section(1, "08:00", "08:50")]
    assert _put(client, headers, "A校区", configured).status_code == 200
    student = _user(db_session, "b09_bell_reader")
    rows = [
        CourseMeeting(
            user_id=student.id, term=TERM, course_name=name, weekday=weekday,
            section_start=1, section_end=2, teacher=None, location=None,
            weeks_csv="1,3,5", source_batch_id=None, campus=campus,
        )
        for name, weekday, campus in [
            ("合成乙课程", 2, "B校区"), ("合成甲课程", 1, "A校区"),
            ("合成丙课程", 3, None),
        ]
    ]
    db_session.add_all(rows)
    db_session.commit()
    _login(client, "b09_bell_reader")
    response = _get(client, "A校区")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["campus"] == "A校区"
    assert body["sections"] == configured
    assert len(body["meetings"]) == 3
    assert all(set(row) == MEETING_KEYS for row in body["meetings"])
    assert [(row["weekday"], row["campus"]) for row in body["meetings"]] == [
        (1, "A校区"), (2, "B校区"), (3, None),
    ]
    assert all(row["weeks"] == [1, 3, 5] for row in body["meetings"])
    assert all(row["weeks_csv"] == "1,3,5" for row in body["meetings"])
