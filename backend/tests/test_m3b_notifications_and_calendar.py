"""M3-B observable notification/calendar behavior against private real databases."""
from datetime import date, datetime, timedelta, timezone
import json

import pytest
import sqlalchemy as sa

from app.auth.service import Actor, require_actor
from app.core.clock import clock
from app.db.models import (AcademicBellSchedule, AcademicCalendarEvent, AcademicTermCalendar,
                           CourseMeeting, Document, DocumentVersion, IngestionTask,
                           School, StudyTask, User, UserPreference)

API = "/api/v1"
NOW = datetime(2026, 11, 25, 1, 50, tzinfo=timezone.utc)  # Wednesday 09:50 Shanghai


def user(db, name="student", role="student", school_id=3442):
    row = User(username="m3b_" + name, password_hash="synthetic", role=role,
               display_name=name, department="CS", grade="2026", school_id=school_id)
    db.add(row)
    db.commit()
    return row


def actor(row):
    return Actor(row.id, row.role, 0, row.status, row.username, row.display_name,
                 row.department, row.grade, row.school_id)


@pytest.fixture
def signed(client, db_session, monkeypatch):
    from app.main import app
    row = user(db_session)
    who = actor(row)
    monkeypatch.setattr(clock, "now", lambda: NOW)
    app.dependency_overrides[require_actor] = lambda: who
    yield client, db_session, who
    app.dependency_overrides.clear()


def calendar(db, term="term", school_id=3442, start=date(2026, 9, 7), weeks=20):
    row = AcademicTermCalendar(term=term, school_id=school_id, start_date=start, total_weeks=weeks)
    db.add(row)
    db.commit()
    return row


def test_calendar_unconfigured_does_not_create_preferences(signed):
    client, db, _ = signed
    response = client.get(API + "/academics/calendar/current")
    assert response.status_code == 200
    assert response.json() == dict(term=None, today="2026-11-25", weekday=3,
                                   term_start_date=None, total_weeks=None, current_week=None,
                                   status="unconfigured", source="none")
    assert db.scalar(sa.select(sa.func.count()).select_from(UserPreference)) == 0


@pytest.mark.parametrize("start,weeks,status,week", [
    (date(2026, 11, 30), 20, "before_term", None),
    (date(2026, 9, 7), 20, "in_term", 12),
    (date(2026, 9, 7), 1, "after_term", None),
])
def test_calendar_explicit_status_and_no_other_term_fallback(signed, start, weeks, status, week):
    client, db, _ = signed
    calendar(db, start=start, weeks=weeks)
    body = client.get(API + "/academics/calendar/current?term=term").json()
    assert (body["status"], body["current_week"], body["source"]) == (status, week, "academic_calendar")
    assert client.get(API + "/academics/calendar/current?term=missing").json()["status"] == "unconfigured"
    assert client.get(API + "/academics/calendar/current", params={"term": "x" * 33}).status_code == 422


def test_notifications_empty_has_all_kind_counts_and_no_preference_write(signed):
    client, db, _ = signed
    response = client.get(API + "/notifications/unread-count")
    assert response.status_code == 200
    assert response.json() == {"unread_count": 0, "by_kind": dict.fromkeys(
        ["ddl_due", "class_soon", "community_reply", "campus_doc", "system"], 0)}
    assert client.get(API + "/notifications").json() == dict(items=[], unread_count=0, next_cursor=None, has_more=False)
    assert db.scalar(sa.select(sa.func.count()).select_from(UserPreference)) == 0


def test_notification_crud_keyset_idor_and_read_all(signed):
    from app.notifications.service import insert_notification
    client, db, who = signed
    other = user(db, "other")
    for n in range(5):
        assert insert_notification(db, who.user_id, "system", f"s:{n}", f"Notice {n}", link_path="/today")
    insert_notification(db, other.id, "system", "foreign", "Foreign", link_path="/today")
    db.commit()
    first = client.get(API + "/notifications?limit=2").json()
    assert [i["title"] for i in first["items"]] == ["Notice 4", "Notice 3"]
    assert first["has_more"] is True and first["next_cursor"] == first["items"][-1]["id"]
    second = client.get(API + "/notifications", params={"limit": 2, "cursor": first["next_cursor"]}).json()
    assert [i["title"] for i in second["items"]] == ["Notice 2", "Notice 1"]
    ident = first["items"][0]["id"]
    assert client.post(f"{API}/notifications/{ident}/read").json()["unread_count"] == 4
    stamp = client.get(API + "/notifications").json()["items"][0]["read_at"]
    assert client.post(f"{API}/notifications/{ident}/read").status_code == 200
    assert client.get(API + "/notifications").json()["items"][0]["read_at"] == stamp
    foreign = db.scalar(sa.text("SELECT id FROM user_notification WHERE user_id=:u"), {"u": other.id})
    for target in (foreign, 99999):
        response = client.post(f"{API}/notifications/{target}/read")
        assert response.status_code == 404 and response.json()["code"] == "NOT_FOUND"
    assert client.post(API + "/notifications/read-all", json={"kind": "system"}).json() == dict(ok=True, updated=4, unread_count=0)
    assert db.scalar(sa.text("SELECT is_read FROM user_notification WHERE user_id=:u"), {"u": other.id}) == 0
    for query in ("cursor=0", "limit=0", "kind=bogus"):
        assert client.get(API + "/notifications?" + query).status_code == 422
    assert client.post(API + "/notifications/read-all", json={"kind": "bogus"}).status_code == 422


def test_calendar_auto_school_priority_covering_and_existing_term(signed):
    client, db, who = signed
    db.add(School(id=9901, code="M3BOTHER", name="Synthetic other"))
    db.commit()
    calendar(db, "other", 9901, date(2026, 11, 23))
    calendar(db, "global", None, date(2026, 11, 23))
    calendar(db, "school", 3442)
    assert client.get(API + "/academics/calendar/current").json()["term"] == "school"
    db.add(UserPreference(user_id=who.user_id, current_term="other"))
    db.commit()
    assert client.get(API + "/academics/calendar/current").json()["status"] == "unconfigured"
    assert client.get(API + "/academics/calendar/current?term=global").json()["term"] == "global"


def test_calendar_covering_global_beats_noncovering_school_then_recent_fallback(signed):
    client, db, _ = signed
    school = calendar(db, "old", 3442, date(2026, 1, 5), 1)
    common = calendar(db, "global", None)
    assert client.get(API + "/academics/calendar/current").json()["term"] == "global"
    db.delete(common)
    db.commit()
    assert client.get(API + "/academics/calendar/current").json()["term"] == school.term


@pytest.mark.parametrize("kind,days,hours,status,deleted,want", [
    ("deadline", 0, 24, "todo", False, "soon_24h"),
    ("deadline", 0, 24.01, "todo", False, None),
    ("deadline", 0, -168, "todo", False, "overdue:2026-11-25"),
    ("deadline", 0, -168.01, "todo", False, None),
    ("task", -7, None, "todo", False, "overdue:2026-11-25"),
    ("task", -8, None, "todo", False, None),
    ("task", 0, None, "todo", False, None),
    ("task", -1, None, "done", False, None),
    ("task", -1, None, "todo", True, None),
])
def test_ddl_time_status_and_tombstone_boundaries(signed, kind, days, hours, status, deleted, want):
    client, db, who = signed
    task = StudyTask(owner_id=who.user_id, title="Synthetic task", kind=kind,
                     scheduled_date=date(2026, 11, 25) + timedelta(days=days), status=status,
                     due_at=(NOW + timedelta(hours=hours)).replace(tzinfo=None) if hours is not None else None,
                     deleted_at=NOW.replace(tzinfo=None) if deleted else None)
    db.add(task)
    db.commit()
    body = client.get(API + "/notifications").json()
    assert body["unread_count"] == int(want is not None)
    if want:
        assert body["items"][0]["meta"] == {"task_id": task.id}
        assert db.scalar(sa.text("SELECT dedup_key FROM user_notification")) == f"ddl_due:task:{task.id}:{want}"
    assert client.get(API + "/notifications").json()["unread_count"] == body["unread_count"]


@pytest.mark.parametrize("offset_us,title,suffix", [
    (-1, "任务已逾期", "overdue:2026-11-25"),
    (0, "任务已逾期", "overdue:2026-11-25"),
    (1, "任务即将到期", "soon_24h"),
])
def test_deadline_exact_now_boundary_keeps_title_and_dedup_consistent(signed, offset_us, title, suffix):
    from app.notifications.service import _ddl_candidates

    client, db, who = signed
    task = StudyTask(owner_id=who.user_id, title="Exact boundary", kind="deadline",
                     scheduled_date=date(2026, 11, 25),
                     due_at=(NOW + timedelta(microseconds=offset_us)).replace(tzinfo=None))
    db.add(task)
    db.commit()

    response = client.get(API + "/notifications")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["unread_count"] == 1
    assert len(body["items"]) == 1
    assert body["items"][0]["title"] == title
    assert body["items"][0]["meta"] == {"task_id": task.id}
    assert db.scalar(sa.text("SELECT dedup_key FROM user_notification")) == f"ddl_due:task:{task.id}:{suffix}"
    # The SQL CASE must exclude the same key emitted by Python, including equality.
    assert list(_ddl_candidates(who, db, None)) == []
    assert client.get(API + "/notifications").json()["unread_count"] == 1
    assert db.scalar(sa.text("SELECT COUNT(*) FROM user_notification")) == 1


def test_ddl_disabled_foreign_tasks_and_twenty_per_source(signed):
    client, db, who = signed
    other = user(db, "task_other")
    db.add(StudyTask(owner_id=other.id, title="Private other", scheduled_date=date(2026, 11, 24)))
    db.add_all([StudyTask(owner_id=who.user_id, title=f"Task {n}", scheduled_date=date(2026, 11, 24)) for n in range(25)])
    pref = UserPreference(user_id=who.user_id, notify_ddl_enabled=False)
    db.add(pref)
    db.commit()
    assert client.get(API + "/notifications").json()["items"] == []
    pref.notify_ddl_enabled = True
    db.commit()
    body = client.get(API + "/notifications?limit=500").json()
    assert len(body["items"]) == 20 and body["unread_count"] == 20
    assert all(i["body"] != "Private other" for i in body["items"])


@pytest.mark.parametrize("weeks,minutes,bell,off_day,start,want", [
    ("12", 15, True, None, "10:00", 1),
    ("11,13", 15, True, None, "10:00", 0),
    ("broken", 15, True, None, "10:00", 0),
    ("12", 0, True, None, "10:00", 0),
    ("12", 15, False, None, "10:00", 0),
    ("12", 15, True, "holiday", "10:00", 0),
    ("12", 15, True, "suspension", "10:00", 0),
    ("12", 15, True, None, "09:50", 0),
    ("12", 15, True, None, "10:05", 1),
    ("12", 15, True, None, "10:06", 0),
])
def test_class_teaching_week_switch_holiday_and_strict_time(signed, weeks, minutes, bell, off_day, start, want):
    client, db, who = signed
    calendar(db)
    db.add(UserPreference(user_id=who.user_id, notify_before_class_minutes=minutes))
    db.add(CourseMeeting(user_id=who.user_id, term="term", course_name="Synthetic course",
                         weekday=3, section_start=1, section_end=2, weeks_csv=weeks))
    if bell:
        db.add(AcademicBellSchedule(campus="default", section_no=1, start_time=start, end_time="10:45"))
    if off_day:
        db.add(AcademicCalendarEvent(term="term", event_date=date(2026, 11, 25), kind=off_day))
    db.commit()
    body = client.get(API + "/notifications").json()
    assert body["unread_count"] == want
    if want:
        assert body["items"][0]["kind"] == "class_soon"


def test_class_custom_period_override_and_missing_section_falls_back(signed):
    client, db, who = signed
    calendar(db)
    pref = UserPreference(user_id=who.user_id, custom_period_times_json=json.dumps([
        {"section_no": 1, "start_time": "10:00", "end_time": "10:45"}]))
    db.add(pref)
    db.add_all([CourseMeeting(user_id=who.user_id, term="term", course_name=f"Course {n}", weekday=3,
                              section_start=n, section_end=n, weeks_csv="12", campus="campus") for n in (1, 2)])
    db.add_all([AcademicBellSchedule(campus="campus", section_no=n, start_time="10:00" if n == 2 else "11:00", end_time="11:45") for n in (1, 2)])
    db.commit()
    assert client.get(API + "/notifications/unread-count").json()["by_kind"]["class_soon"] == 2


def campus_version(db, name="Document", **overrides):
    school_id = overrides.pop("school_id", 3442)
    scope = overrides.pop("scope", "campus")
    doc_status = overrides.pop("doc_status", "active")
    document = Document(title=name, scope=scope, school_id=school_id, status=doc_status)
    db.add(document)
    db.flush()
    attrs = dict(status="published", build_state="succeeded", chunk_count=1,
                 published_at=date(2026, 11, 25), updated_at=NOW.replace(tzinfo=None))
    attrs.update(overrides)
    version = DocumentVersion(document_id=document.id, version_no=1, **attrs)
    db.add(version)
    db.commit()
    return document, version


@pytest.mark.parametrize("overrides,want", [
    ({}, 1), ({"school_id": None}, 1), ({"school_id": 9901}, 0),
    ({"departments_json": '["Math"]'}, 0), ({"grades_json": '["2025"]'}, 0),
    ({"departments_json": '["CS"]', "grades_json": '["2026"]'}, 1),
    ({"published_at": date(2026, 11, 11)}, 1), ({"published_at": date(2026, 11, 10)}, 0),
    ({"published_at": date(2026, 11, 26)}, 0), ({"published_at": None}, 1),
    ({"published_at": None, "updated_at": datetime(2026, 11, 10, 16)}, 1),
    ({"expires_at": date(2026, 11, 24)}, 0), ({"effective_at": date(2026, 11, 26)}, 0),
    ({"build_state": "failed"}, 0), ({"build_state": "ready"}, 1),
    ({"chunk_count": 0}, 0), ({"status": "ready"}, 0),
    ({"scope": "personal"}, 0), ({"doc_status": "deleted"}, 0),
])
def test_campus_publication_window_school_and_applicability(signed, overrides, want):
    client, db, _ = signed
    db.add(School(id=9901, code="M3BOTHER", name="Other", has_campus_kb=True))
    school = db.get(School, 3442)
    school.has_campus_kb = True
    db.commit()
    document, version = campus_version(db, **overrides)
    body = client.get(API + "/notifications").json()
    assert body["unread_count"] == want
    if want:
        assert body["items"][0]["meta"] == {"document_id": document.id, "version_id": version.id}


@pytest.mark.parametrize("active,kb", [(False, True), (True, False)])
def test_campus_disabled_school_suppresses_notifications(signed, active, kb):
    client, db, _ = signed
    school = db.get(School, 3442)
    school.is_active, school.has_campus_kb = active, kb
    db.commit()
    campus_version(db)
    assert client.get(API + "/notifications").json()["items"] == []


def test_community_reply_replay_and_restriction_events_share_commit(signed, monkeypatch):
    from app.community import service as chat
    from app.db.models import ChatRoom, UserNotification
    client, db, who = signed
    replier = user(db, "replier")
    admin = user(db, "admin", "admin")
    room = ChatRoom(name="Synthetic", school_id=3442)
    db.add(room)
    db.commit()
    parent, _ = chat.persist_message(who, db, room.id, "Parent", None, "parent")
    reply, _ = chat.persist_message(actor(replier), db, room.id, "Reply", parent["id"], "reply")
    assert chat.persist_message(actor(replier), db, room.id, "Reply", parent["id"], "reply")[1] is True
    assert db.scalar(sa.select(sa.func.count()).select_from(UserNotification).where(UserNotification.kind == "community_reply")) == 1
    chat.persist_message(who, db, room.id, "Self", parent["id"], "self")
    assert db.scalar(sa.select(sa.func.count()).select_from(UserNotification).where(UserNotification.kind == "community_reply")) == 1
    restriction = chat.restrict_user(actor(admin), db, who.user_id, "Synthetic rule", 30)
    chat.revoke_restriction(actor(admin), db, restriction["id"])
    assert client.get(API + "/notifications/unread-count").json()["by_kind"] == dict(
        ddl_due=0, class_soon=0, community_reply=1, campus_doc=0, system=2)


def test_feedback_resolved_only_and_privacy_deletes_kind_without_new_export_keys(signed):
    from app.admin.routes import FeedbackPatch, patch_feedback
    from app.auth.service import hash_password
    from app.db.models import Conversation, Feedback, Message
    from app.notifications.service import insert_notification
    client, db, who = signed
    admin = user(db, "feedback_admin", "admin")
    owner = db.get(User, who.user_id)
    owner.password_hash = hash_password("m3b-synthetic-password")
    conv = Conversation(user_id=who.user_id, scope="campus")
    db.add(conv)
    db.flush()
    message = Message(conversation_id=conv.id, role="assistant")
    db.add(message)
    db.flush()
    feedback = Feedback(message_id=message.id, user_id=who.user_id)
    db.add(feedback)
    db.commit()
    patch_feedback(feedback.id, FeedbackPatch(status="processing", resolution=""), actor(admin), db)
    assert client.get(API + "/notifications").json()["items"] == []
    for _ in range(2):
        patch_feedback(feedback.id, FeedbackPatch(status="resolved", resolution="Synthetic fixed"), actor(admin), db)
    assert client.get(API + "/notifications/unread-count").json()["unread_count"] == 1
    for kind in ("ddl_due", "class_soon"):
        insert_notification(db, who.user_id, kind, kind, kind)
    db.commit()
    exported = client.get(API + "/privacy/export")
    assert exported.status_code == 200 and len(exported.json()) == 14
    for scope, removed in [("study", {"study": 0}), ("academics", {
        "course_meetings": 0, "grade_attempts": 0, "academic_import_records": 0, "academic_import_batches": 0})]:
        response = client.post(API + "/privacy/delete-request", json={
            "confirm": True, "password": "m3b-synthetic-password", "scopes": [scope]})
        assert response.status_code == 200, response.text
        assert response.json()["removed"] == removed
    assert [i["kind"] for i in client.get(API + "/notifications").json()["items"]] == ["system"]


def test_admin_lazy_sources_exclude_personal_and_student_events(signed):
    from app.main import app
    client, db, who = signed
    admin = user(db, "ops", "admin")
    app.dependency_overrides[require_actor] = lambda: actor(admin)
    db.add(StudyTask(owner_id=admin.id, title="Private admin task", scheduled_date=date(2026, 11, 24)))
    for scope in ("campus", "personal"):
        _, pending = campus_version(db, name=scope + " ready", scope=scope, status="ready")
        _, failed = campus_version(db, name=scope + " failed", scope=scope, status="failed")
        db.add(IngestionTask(version_id=failed.id, status="dead_letter"))
    db.commit()
    items = client.get(API + "/notifications").json()["items"]
    assert len(items) == 2 and {i["kind"] for i in items} == {"system"}
    assert {i["body"] for i in items} == {"campus ready", "campus failed"}
    app.dependency_overrides[require_actor] = lambda: who
    assert client.get(API + "/notifications").json()["items"] == []


def test_duplicate_get_has_no_write_or_commit_and_bad_meta_is_safe(signed):
    from app.notifications.service import insert_notification
    from sqlalchemy.orm import Session
    client, db, who = signed
    insert_notification(db, who.user_id, "system", "safe", "Safe")
    db.execute(sa.text("UPDATE user_notification SET meta_json='[1]'"))
    db.commit()
    operations, commits = [], []
    def capture(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().split()[0].upper() in {"INSERT", "UPDATE", "DELETE"}:
            operations.append(statement)
    def committed(session):
        commits.append(True)
    sa.event.listen(db.get_bind(), "before_cursor_execute", capture)
    sa.event.listen(Session, "after_commit", committed)
    try:
        assert client.get(API + "/notifications").json()["items"][0]["meta"] == {}
        assert client.get(API + "/notifications/unread-count").json()["unread_count"] == 1
    finally:
        sa.event.remove(db.get_bind(), "before_cursor_execute", capture)
        sa.event.remove(Session, "after_commit", committed)
    assert operations == [] and commits == []


@pytest.mark.parametrize("path", ["//evil", "\\\\evil", "https://evil", "/\\evil", ""])
def test_notification_rejects_unsafe_link_before_insert(signed, path):
    from app.core.errors import AppError
    from app.notifications.service import insert_notification
    _, db, who = signed
    with pytest.raises(AppError):
        insert_notification(db, who.user_id, "system", "unsafe", "Unsafe", link_path=path)
    assert db.scalar(sa.text("SELECT COUNT(*) FROM user_notification")) == 0


def test_notification_user_lookup_has_single_and_composite_indexes(signed):
    _, db, _ = signed
    indexes = {row["name"]: row["column_names"] for row in sa.inspect(db.get_bind()).get_indexes("user_notification")}
    assert indexes["ix_user_notification_user_id"] == ["user_id"]
    assert indexes["ix_user_notification_user_read_id"] == ["user_id", "is_read", "id"]


@pytest.mark.parametrize("school_first", [False, True])
def test_school_bell_wins_same_section_regardless_of_row_order(school_first):
    from app.notifications.service import _bell_times
    common = AcademicBellSchedule(campus="default", section_no=1, start_time="11:00", end_time="11:45", school_id=None)
    school = AcademicBellSchedule(campus="default", section_no=1, start_time="10:00", end_time="10:45", school_id=3442)
    fallback = AcademicBellSchedule(campus="default", section_no=2, start_time="10:05", end_time="10:50", school_id=None)
    rows = [school, common, fallback] if school_first else [common, fallback, school]
    assert _bell_times(rows, 3442) == {("default", 1): "10:00", ("default", 2): "10:05"}


def test_concurrent_database_dedup_has_one_winner(signed):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy.orm import Session
    from app.notifications.service import insert_notification
    _, db, who = signed
    bind, uid = db.get_bind(), who.user_id
    db.rollback()
    barrier = Barrier(2, timeout=10)
    def synchronize(conn, cursor, statement, parameters, context, many):
        if statement.startswith("SELECT user_notification.id"):
            barrier.wait()
    def worker():
        with Session(bind) as session:
            inserted = insert_notification(session, uid, "system", "concurrent-key", "Concurrent")
            session.commit()
            return inserted
    sa.event.listen(bind, "after_cursor_execute", synchronize)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(worker) for _ in range(2)]
            assert sorted(f.result(timeout=15) for f in futures) == [False, True]
    finally:
        sa.event.remove(bind, "after_cursor_execute", synchronize)
    assert db.scalar(sa.text("SELECT COUNT(*) FROM user_notification WHERE dedup_key='concurrent-key'")) == 1


@pytest.mark.parametrize("has_calendar,start,weeks", [
    (False, date(2026, 9, 7), 20), (True, date(2026, 11, 30), 20),
    (True, date(2026, 9, 7), 1),
])
def test_class_unknown_before_and_after_term_skip(signed, has_calendar, start, weeks):
    client, db, who = signed
    if has_calendar:
        calendar(db, start=start, weeks=weeks)
    db.add(CourseMeeting(user_id=who.user_id, term="term", course_name="Unknown week",
                         weekday=3, section_start=1, section_end=1, weeks_csv="1,12"))
    db.add(AcademicBellSchedule(campus="default", section_no=1, start_time="10:00", end_time="10:45"))
    db.commit()
    assert client.get(API + "/notifications").json()["items"] == []


def test_api_unread_filter_kind_read_all_and_fifty_clamp(signed):
    from app.notifications.service import insert_notification
    client, db, who = signed
    for n in range(55):
        insert_notification(db, who.user_id, "system", f"limit:{n}", f"Notice {n}")
    insert_notification(db, who.user_id, "community_reply", "reply", "Reply")
    db.commit()
    page = client.get(API + "/notifications?limit=999&kind=system").json()
    assert len(page["items"]) == 50 and page["has_more"] is True
    assert client.post(API + "/notifications/read-all", json={"kind": "system"}).json()["updated"] == 55
    unread = client.get(API + "/notifications?unread_only=true").json()
    assert [i["kind"] for i in unread["items"]] == ["community_reply"]
    assert client.post(API + "/notifications/read-all").json() == dict(ok=True, updated=1, unread_count=0)


def test_reply_to_admin_does_not_create_student_notification(signed):
    from app.community import service as chat
    from app.db.models import ChatRoom
    _, db, who = signed
    admin = user(db, "parent_admin", "admin")
    room = ChatRoom(name="Admin parent", school_id=3442)
    db.add(room)
    db.commit()
    parent, _ = chat.persist_message(actor(admin), db, room.id, "Admin parent", None, "admin-parent")
    chat.persist_message(who, db, room.id, "Student reply", parent["id"], "student-reply")
    assert db.scalar(sa.text("SELECT COUNT(*) FROM user_notification")) == 0


def test_reply_failure_rolls_back_message_event_and_notification(signed, monkeypatch):
    from app.community import service as chat
    from app.db.models import ChatMessage, ChatRoom, RoomEvent
    _, db, who = signed
    sender = user(db, "rollback_sender")
    room = ChatRoom(name="Rollback", school_id=3442)
    db.add(room)
    db.commit()
    parent, _ = chat.persist_message(who, db, room.id, "Parent", None, "rollback-parent")
    room_id = room.id
    def failed_commit():
        raise RuntimeError("Synthetic commit failure")
    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", failed_commit)
        with pytest.raises(RuntimeError, match="Synthetic commit failure"):
            chat.persist_message(actor(sender), db, room_id, "Reply", parent["id"], "rollback-reply")
        db.rollback()
    assert db.scalar(sa.select(sa.func.count()).select_from(ChatMessage).where(ChatMessage.room_id == room_id)) == 1
    assert db.scalar(sa.select(sa.func.count()).select_from(RoomEvent).where(RoomEvent.room_id == room_id)) == 1
    assert db.scalar(sa.text("SELECT COUNT(*) FROM user_notification")) == 0


def test_privacy_failure_restores_both_notification_and_task(signed, monkeypatch):
    from app.auth.service import hash_password
    from app.notifications.service import insert_notification
    from app.privacy import routes as privacy
    _, db, who = signed
    owner = db.get(User, who.user_id)
    owner.password_hash = hash_password("m3b-rollback-password")
    db.add(StudyTask(owner_id=who.user_id, title="Rollback task", scheduled_date=date(2026, 11, 25)))
    insert_notification(db, who.user_id, "ddl_due", "rollback-task", "Rollback")
    db.commit()
    def fail(*args):
        raise RuntimeError("Synthetic invalidation failure")
    monkeypatch.setattr(privacy, "_invalidate_mutations", fail)
    with pytest.raises(RuntimeError, match="Synthetic invalidation failure"):
        privacy.delete_request(privacy.DeleteInput(confirm=True, password="m3b-rollback-password", scopes=["study"]), who, db)
    assert db.scalar(sa.text("SELECT COUNT(*) FROM user_notification")) == 1
    assert db.scalar(sa.text("SELECT COUNT(*) FROM study_task")) == 1


def test_notification_endpoints_require_login(client):
    assert client.get(API + "/notifications").status_code == 401
    assert client.get(API + "/notifications/unread-count").status_code == 401
    assert client.get(API + "/academics/calendar/current").status_code == 401
    assert client.post(API + "/notifications/1/read").status_code == 401
    assert client.post(API + "/notifications/read-all").status_code == 401


@pytest.mark.parametrize("drift", [False, True])
def test_0011_predecessor_admission_checks_schema_before_upgrade(tmp_path, drift):
    from alembic import command
    from app.core import migrations as migrations
    engine = sa.create_engine("sqlite:///" + (tmp_path / "m3b-predecessor.db").as_posix())
    try:
        with engine.begin() as conn:
            cfg = migrations._build_config()
            migrations._attach(cfg, conn)
            command.upgrade(cfg, "0011_m2b_hybrid_rag")
            if drift:
                conn.exec_driver_sql("ALTER TABLE study_task ADD COLUMN unapproved TEXT")
        with engine.connect() as conn:
            if drift:
                with pytest.raises(migrations.SchemaMismatchError):
                    migrations.ensure_current(conn)
                assert conn.scalar(sa.text("SELECT version_num FROM alembic_version")) == "0011_m2b_hybrid_rag"
                assert "user_notification" not in sa.inspect(conn).get_table_names()
            else:
                result = migrations.ensure_current(conn)
                assert (result.action, result.revision, result.tables) == ("upgraded", "0014_m4b_community", 51)
                assert migrations.ensure_current(conn).action == "unchanged"
    finally:
        engine.dispose()
