"""B10-2 migration and HTTP contracts using private synthetic SQLite data."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.auth.service import hash_password
from app.core.migrations import ensure_current
from app.db.models import AcademicImportBatch, Document, DocumentVersion, GradeAttempt, User

API = "/api/v1"
ORIGIN = "http://127.0.0.1:8000"
PASSWORD = "b10-graduation-synthetic-password"
DEPARTMENT = "合成规则学院"
GRADE = "2022级"
TERM = "2025-2026-1"
PREVIOUS_REVISION = "0006_academic_source_provenance"
HEAD_REVISION = "0015_remove_community"
MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"
OLD_MIGRATION_SHA256 = {
    "0001_baseline.py": "3d2edd94d5e0ed36048f1f3ad71e24a6ad21eb591bf4a8df9f81f5f2229b17dc",
    "0002_transaction_foundation.py": "92460217dfa448728b0d5bc9912b7cd79fded3277be25b98d25460262b38c476",
    "0003_task_planned_start_time.py": "032fd474fe7293a953cc8d0dde2c2b641a533c3cecdd2916bbf1ec96333c757e",
    "0004_academic_import.py": "45782690edda953baac2ab75e0105d9c3614001a600957eed0cf64097474f7e0",
    "0005_academic_calendar_schedule.py": "a18f38ac059b4e5321addf796d8596c992e69099ce43de87fe19118023679e2e",
    "0006_academic_source_provenance.py": "2419e80c55c16c60e60665bc1a649024576d64fb9a8cdfb061b2887d418e4157",
}
SOURCE_REF_KEYS = {
    "source_kind", "source_id", "label", "scope", "publisher", "source_url",
    "file_name", "file_sha256", "captured_at", "effective_at", "expires_at",
    "usable", "availability_status", "block_reason",
}
BRANCH_KEYS = {"kind", "status", "reason_code", "rule", "items", "totals"}
ITEM_KEYS = {"id", "title", "status", "reason_code", "required", "earned", "deficit"}
NULL_TOTALS = {"required": None, "earned": None, "deficit": None}


def _migrate(path: Path, target: str, *, downgrade: bool = False) -> None:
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


def _business_tables(raw) -> set[str]:
    return {
        row[0]
        for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")
        if not row[0].startswith("sqlite_") and row[0] != "alembic_version"
    }


def _schema(raw) -> list[tuple]:
    return raw.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master "
        "WHERE name NOT LIKE 'sqlite_%' AND tbl_name != 'alembic_version' "
        "ORDER BY type,name"
    ).fetchall()


def test_c1_head_chain_and_six_old_migration_scripts_are_byte_identical():
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == [HEAD_REVISION]
    assert scripts.get_revision(HEAD_REVISION).down_revision == "0014_m4b_community"
    for name, expected in OLD_MIGRATION_SHA256.items():
        actual = hashlib.sha256((MIGRATIONS_DIR / "versions" / name).read_bytes()).hexdigest()
        assert actual == expected, name


def test_c1_ensure_current_upgrades_real_0006_and_downgrade_restores_exact_schema(tmp_path):
    path = tmp_path / "graduation-rule-migration.sqlite3"
    _migrate(path, PREVIOUS_REVISION)
    with closing(sqlite3.connect(path)) as raw:
        old_tables = _business_tables(raw)
        assert len(old_tables) == 34
        assert "academic_graduation_rule" not in old_tables
        old_schema = _schema(raw)

    engine = sa.create_engine(f"sqlite:///{path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            result = ensure_current(connection)
        assert (result.action, result.revision, result.tables) == ("upgraded", HEAD_REVISION, 45)
    finally:
        engine.dispose()

    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("SELECT version_num FROM alembic_version").fetchone() == (HEAD_REVISION,)
        assert _business_tables(raw) == (old_tables | {"academic_graduation_rule", "track_target", "track_school_rule", "school", "user_preference", "user_llm_setting", "sync_op_log", "document_section", "document_cross_ref", "retrieval_ticket_use", "user_notification", 'personal_wiki_page', 'personal_wiki_source', 'wiki_compile_task', 'feed_share', 'citation_click_log', 'eval_candidate', }) - {'chat_restriction', 'chat_report', 'chat_room', 'room_event', 'chat_message', 'feed_share'}
        touched = {"chat_report", "chat_restriction","chat_message", "room_event", "chat_message", "room_event", "academic_graduation_rule", "track_target", "track_school_rule", "school", "user_preference", "user_llm_setting", "sync_op_log", "user", "document", "chat_room", "academic_term_calendar", "academic_bell_schedule", "study_plan", "study_task", "focus_session", "daily_checkin", "message", "document_section", "document_cross_ref", "document_version", "document_chunk", "retrieval_ticket_use", "user_notification", 'personal_wiki_page', 'personal_wiki_source', 'wiki_compile_task', 'feed_share', 'citation_click_log', 'eval_candidate', }
        assert [entry for entry in _schema(raw) if entry[2] not in touched] == [entry for entry in old_schema if entry[2] not in touched]
        assert raw.execute("SELECT COUNT(*) FROM academic_graduation_rule").fetchone() == (0,)
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []

    _migrate(path, PREVIOUS_REVISION, downgrade=True)
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("SELECT version_num FROM alembic_version").fetchone() == (PREVIOUS_REVISION,)
        assert _business_tables(raw) == old_tables
        retired = {"feed_share", "chat_room", "chat_message", "chat_report", "chat_restriction", "room_event"}
        restored = [r for r in _schema(raw) if r[2] not in retired and r[2] != "daily_checkin"]
        original = [r for r in old_schema if r[2] not in retired and r[2] != "daily_checkin"]
        assert restored == original
        checkin_columns = raw.execute("PRAGMA table_info(daily_checkin)").fetchall()
        assert [row[1] for row in checkin_columns] == ["id", "user_id", "local_date", "note", "share_note", "created_at"]
        assert raw.execute("PRAGMA foreign_key_list(daily_checkin)").fetchall()[0][2:7] == ("user", "user_id", "id", "NO ACTION", "CASCADE")
        checkin_indexes = raw.execute("PRAGMA index_list(daily_checkin)").fetchall()
        index_shapes = {
            (bool(index[2]), tuple(item[2] for item in raw.execute(f'PRAGMA index_info("{index[1]}")')))
            for index in checkin_indexes
        }
        assert (True, ("user_id", "local_date")) in index_shapes
        assert (False, ("user_id",)) in index_shapes and (False, ("local_date",)) in index_shapes
        assert raw.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []


def _make_user(db, username="b102_graduation_student", *, role="student", department=DEPARTMENT, grade=GRADE):
    user = User(
        username=username,
        password_hash=hash_password(PASSWORD),
        role=role,
        display_name="合成核对学生",
        department=department,
        grade=grade,
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(user)
    db.commit()
    return user


def _login(client, user):
    from tests.owner_support import login_headers
    return login_headers(client, user)


@pytest.fixture
def graduation_actor(client, db_session):
    user = _make_user(db_session)
    return user, _login(client, user)


def test_c10_empty_grades_are_200_with_null_term_and_two_empty_arrays(client, graduation_actor):
    _, headers = graduation_actor
    response = client.get(f"{API}/academics/grades", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"term": None, "items": [], "courses": []}


def test_c14_new_database_has_no_rules_and_both_branches_are_rule_missing(client, db_session, graduation_actor):
    from app.db.models import AcademicGraduationRule

    user, headers = graduation_actor
    assert db_session.scalar(sa.select(sa.func.count()).select_from(AcademicGraduationRule)) == 0
    response = client.get(f"{API}/academics/graduation", headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) == {"student", "graduation", "degree"}
    assert payload["student"] == {"department": user.department, "grade": user.grade}
    for kind in ("graduation", "degree"):
        assert payload[kind] == {
            "kind": kind,
            "status": "unknown",
            "reason_code": "rule_missing",
            "rule": None,
            "items": [],
            "totals": NULL_TOTALS,
        }
    db_session.expire_all()
    assert db_session.scalar(sa.select(sa.func.count()).select_from(AcademicGraduationRule)) == 0


@pytest.fixture(autouse=True)
def graduation_source_today(monkeypatch):
    from app.core.clock import clock

    monkeypatch.setattr(clock, "local_date", lambda moment=None: date(2026, 11, 20))


def _make_version(
    db, user, *, scope="campus", document_status="active", status="published",
    effective_at=None, expires_at=None,
):
    document = Document(
        title="合成毕业规则来源", scope=scope, status=document_status,
        school_id=3442 if scope == "campus" else None,
        owner_id=user.id if scope == "personal" else None,
    )
    db.add(document)
    db.flush()
    version = DocumentVersion(
        document_id=document.id, version_no=1, status=status,
        file_name="synthetic-rules.txt", file_hash="a" * 64,
        publisher="合成规则发布机构", effective_at=effective_at, expires_at=expires_at,
        uploaded_by=user.id,
    )
    db.add(version)
    db.commit()
    return version


def _make_batch(db, user, *, term=TERM, status="committed", result_revision=1):
    batch = AcademicImportBatch(
        user_id=user.id, kind="grades", source_profile="p1_template",
        source_format="json", term=term, scope="partial", status=status,
        preview_hash="b" * 64, adapter_version="p1-v1", base_revision=0,
        result_revision=result_revision, identity_status="user_attested",
        expires_at=datetime(2026, 11, 20, 1, 30),
    )
    db.add(batch)
    db.commit()
    return batch


def _make_attempt(
    db, user, *, course="合成数学", term=TERM, credit=3, score=90, gpa=4,
    attempt_key="first", source_batch_id=None, course_kind=None,
):
    attempt = GradeAttempt(
        user_id=user.id, term=term, course_name=course, course_kind=course_kind,
        credit=credit, score_raw=str(score) if score is not None else "合格",
        score_numeric=score, gpa=gpa, attempt_key=attempt_key,
        source_batch_id=source_batch_id,
    )
    db.add(attempt)
    db.commit()
    return attempt


def _requirement(
    requirement_id="credit", *, kind="credit_sum", courses=None, threshold=3,
    alternatives=None,
):
    return {
        "id": requirement_id, "title": f"合成要求 {requirement_id}", "kind": kind,
        "courses": ["合成数学"] if courses is None else courses,
        "alternatives": [] if alternatives is None else alternatives,
        "min_credit": threshold if kind == "credit_sum" else None,
        "min_gpa": threshold if kind == "gpa_avg" else None,
        "pass_score": None,
    }


def _rule_json(*requirements):
    return {"requirements": list(requirements) if requirements else [_requirement()]}


def _make_rule(
    db, version, *, kind="graduation", rule_json=None, version_no=1,
    status="published", department=DEPARTMENT, grade=GRADE,
):
    from app.db.models import AcademicGraduationRule

    rule = AcademicGraduationRule(
        department=department, grade=grade, kind=kind, version_no=version_no,
        status=status, source_version_id=version.id,
        rule_json=json.dumps(_rule_json() if rule_json is None else rule_json, ensure_ascii=False),
    )
    db.add(rule)
    db.commit()
    return rule


def _body(version_id, **changes):
    result = {
        "department": DEPARTMENT, "grade": GRADE, "kind": "graduation",
        "source_version_id": version_id, "rule_json": _rule_json(),
    }
    result.update(changes)
    return result


def _put(client, headers, body):
    return client.put(f"{API}/admin/academics/rules", headers=headers, json=body)


def _assert_error(response, status, code):
    assert response.status_code == status, response.text
    payload = response.json()
    assert payload["code"] == code
    assert isinstance(payload["request_id"], str) and payload["request_id"]


def _graduation(client, headers):
    response = client.get(f"{API}/academics/graduation", headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) == {"student", "graduation", "degree"}
    for kind in ("graduation", "degree"):
        branch = payload[kind]
        assert set(branch) == BRANCH_KEYS
        assert branch["kind"] == kind
        assert set(branch["totals"]) == {"required", "earned", "deficit"}
        if branch["rule"] is not None:
            assert set(branch["rule"]) == {"version_no", "source_ref"}
            assert set(branch["rule"]["source_ref"]) == SOURCE_REF_KEYS
        for item in branch["items"]:
            assert set(item) == ITEM_KEYS
    return payload


def _assert_unknown_items(branch, reason, thresholds, *, credit_required):
    assert branch["status"] == "unknown"
    assert branch["reason_code"] == reason
    assert [item["required"] for item in branch["items"]] == thresholds
    for item in branch["items"]:
        assert item["status"] == "unknown"
        assert item["reason_code"] == reason
        assert item["earned"] is None
        assert item["deficit"] is None
    assert branch["totals"] == {"required": credit_required, "earned": None, "deficit": None}


def test_c1_rule_table_has_exact_columns_checks_foreign_key_and_indexes(db_session):
    from app.db.models import AcademicGraduationRule

    inspector = sa.inspect(db_session.get_bind())
    columns = {column["name"]: column for column in inspector.get_columns("academic_graduation_rule")}
    assert set(columns) == {
        "id", "department", "grade", "kind", "version_no", "status",
        "source_version_id", "rule_json", "created_at", "updated_at", "school_id",
    }
    assert all(not column["nullable"] for name, column in columns.items() if name != "school_id")
    assert columns["school_id"]["nullable"]
    assert {name: columns[name]["type"].length for name in ("department", "grade", "kind", "status")} == {
        "department": 64, "grade": 16, "kind": 16, "status": 16,
    }
    assert isinstance(columns["rule_json"]["type"], sa.Text)
    assert inspector.get_pk_constraint("academic_graduation_rule")["constrained_columns"] == ["id"]
    foreign_keys = inspector.get_foreign_keys("academic_graduation_rule")
    assert len(foreign_keys) == 2
    school_fk = next(fk for fk in foreign_keys if fk["constrained_columns"] == ["school_id"])
    assert school_fk["referred_table"] == "school"
    assert school_fk["referred_columns"] == ["id"]
    foreign_keys = [fk for fk in foreign_keys if fk["constrained_columns"] == ["source_version_id"]]
    assert foreign_keys[0]["constrained_columns"] == ["source_version_id"]
    assert foreign_keys[0]["referred_table"] == "document_version"
    assert foreign_keys[0]["referred_columns"] == ["id"]
    assert foreign_keys[0]["options"]["ondelete"] == "RESTRICT"
    constraints = {item["name"]: item for item in inspector.get_unique_constraints("academic_graduation_rule")}
    assert constraints["uq_academic_graduation_rule_version"]["column_names"] == [
        "department", "grade", "kind", "version_no",
    ]
    indexes = {item["name"]: item for item in inspector.get_indexes("academic_graduation_rule")}
    published_index = indexes["uq_academic_graduation_rule_published"]
    assert published_index["unique"] == 1
    assert published_index["column_names"] == ["department", "grade", "kind"]
    predicate = str(published_index["dialect_options"]["sqlite_where"])
    assert predicate.replace(" ", "").replace('"', "").lower() == "status='published'"
    assert "user_id" not in AcademicGraduationRule.__table__.columns


@pytest.mark.parametrize("changes", [
    {"kind": "invalid"}, {"status": "invalid"}, {"version_no": 0},
    {"version_no": -1}, {"source_version_id": 999999},
    {"department": None}, {"grade": None}, {"kind": None},
    {"version_no": None}, {"status": None}, {"source_version_id": None},
    {"rule_json": None}, {"created_at": None}, {"updated_at": None},
])
def test_c1_rule_table_rejects_invalid_values_in_real_database(db_session, changes):
    from app.db.models import AcademicGraduationRule

    user = _make_user(db_session)
    version = _make_version(db_session, user)
    values = {
        "department": DEPARTMENT, "grade": GRADE, "kind": "graduation", "version_no": 1,
        "status": "published", "source_version_id": version.id,
        "rule_json": json.dumps(_rule_json()),
        "created_at": datetime(2026, 11, 20), "updated_at": datetime(2026, 11, 20),
    }
    values.update(changes)
    with pytest.raises(sa.exc.IntegrityError):
        db_session.execute(sa.insert(AcademicGraduationRule.__table__).values(**values))
        db_session.commit()
    db_session.rollback()


def test_c1_c3_partial_unique_version_unique_and_restrict_are_enforced(db_session):
    from app.db.models import AcademicGraduationRule

    user = _make_user(db_session)
    version = _make_version(db_session, user)
    first = _make_rule(db_session, version)
    first_id = first.id
    version_id = version.id
    with pytest.raises(sa.exc.IntegrityError):
        _make_rule(db_session, version, version_no=2)
    db_session.rollback()
    with pytest.raises(sa.exc.IntegrityError):
        _make_rule(db_session, version, status="withdrawn")
    db_session.rollback()
    _make_rule(db_session, version, version_no=2, status="superseded")
    _make_rule(db_session, version, kind="degree")
    with pytest.raises(sa.exc.IntegrityError):
        db_session.execute(sa.delete(DocumentVersion).where(DocumentVersion.id == version_id))
        db_session.commit()
    db_session.rollback()
    assert db_session.get(DocumentVersion, version_id) is not None
    assert db_session.get(AcademicGraduationRule, first_id).status == "published"


def test_c10_grades_are_self_only_sorted_filtered_and_grouped_by_course(client, db_session, graduation_actor):
    user, headers = graduation_actor
    other = _make_user(db_session, "b102_other_student")
    batch = _make_batch(db_session, user)
    latest = _make_attempt(db_session, user, term="2026-2027-1", score=95, attempt_key="retake", source_batch_id=batch.id)
    english = _make_attempt(db_session, user, term=TERM, course="合成英语", credit=2, score=84, source_batch_id=batch.id)
    earliest = _make_attempt(db_session, user, term=TERM, score=60, gpa=1, source_batch_id=batch.id)
    _make_attempt(db_session, other, course="他人成绩")
    response = client.get(f"{API}/academics/grades", headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) == {"term", "items", "courses"}
    assert payload["term"] is None
    assert [item["id"] for item in payload["items"]] == [english.id, earliest.id, latest.id]
    item_keys = {
        "id", "term", "course_name", "course_kind", "credit", "score_raw",
        "score_numeric", "gpa", "attempt_key", "created_at", "source_ref",
    }
    for item in payload["items"]:
        assert set(item) == item_keys
        assert set(item["source_ref"]) == SOURCE_REF_KEYS
        assert item["source_ref"]["source_id"] == batch.id
        assert item["source_ref"]["usable"] is True
        assert isinstance(item["credit"], (int, float))
        assert isinstance(item["score_numeric"], (int, float))
        assert isinstance(item["gpa"], (int, float))
        assert item["course_kind"] is None
    assert [course["course_name"] for course in payload["courses"]] == ["合成数学", "合成英语"]
    assert payload["courses"][0] == {
        "course_name": "合成数学", "attempt_count": 2, "effective_attempt_id": latest.id,
        "credit": 3.0, "score_numeric": 95.0, "gpa": 4.0,
        "source_ref": next(item["source_ref"] for item in payload["items"] if item["id"] == latest.id),
    }
    for course in payload["courses"]:
        assert set(course) == {"course_name", "attempt_count", "effective_attempt_id", "credit", "score_numeric", "gpa", "source_ref"}
        assert set(course["source_ref"]) == SOURCE_REF_KEYS
    filtered = client.get(f"{API}/academics/grades", headers=headers, params={"term": TERM})
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["term"] == TERM
    assert [item["id"] for item in filtered.json()["items"]] == [english.id, earliest.id]
    assert filtered.json()["courses"][0]["effective_attempt_id"] == earliest.id
    empty = client.get(f"{API}/academics/grades", headers=headers, params={"term": "synthetic-absent"})
    assert empty.status_code == 200, empty.text
    assert empty.json() == {"term": "synthetic-absent", "items": [], "courses": []}


@pytest.mark.parametrize("term", ["", "x" * 33, " " + "x" * 32, "x" * 32 + " "])
def test_c10_invalid_term_is_validation_error(client, graduation_actor, term):
    _, headers = graduation_actor
    response = client.get(f"{API}/academics/grades", headers=headers, params={"term": term})
    _assert_error(response, 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("broken_source", ["null", "missing", "other-owner"])
def test_c10_missing_or_inaccessible_batch_is_unlinked_200(client, db_session, b01_db_path, graduation_actor, broken_source):
    user, headers = graduation_actor
    attempt = _make_attempt(db_session, user)
    if broken_source == "missing":
        db_session.rollback()
        with closing(sqlite3.connect(b01_db_path)) as raw:
            raw.execute("UPDATE grade_attempt SET source_batch_id=? WHERE id=?", (999999, attempt.id))
            raw.commit()
    elif broken_source == "other-owner":
        other = _make_user(db_session, "b102_inaccessible_batch_owner")
        batch = _make_batch(db_session, other)
        attempt.source_batch_id = batch.id
        db_session.commit()
    response = client.get(f"{API}/academics/grades", headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    for projection in (payload["items"][0]["source_ref"], payload["courses"][0]["source_ref"]):
        assert set(projection) == SOURCE_REF_KEYS
        assert projection == {
            "source_kind": "academic_batch", "source_id": 0, "label": "无来源",
            "scope": "personal", "publisher": None, "source_url": None,
            "file_name": None, "file_sha256": None, "captured_at": None,
            "effective_at": None, "expires_at": None, "usable": False,
            "availability_status": "blocked_by_source", "block_reason": "source_unlinked",
        }


def test_c12_admin_put_allocates_versions_and_flushes_superseded_before_insert(client, db_session):
    from app.db.models import AcademicGraduationRule

    admin = _make_user(db_session, "b102_rule_admin", role="admin")
    headers = _login(client, admin)
    version = _make_version(db_session, admin)
    first_response = _put(client, headers, _body(version.id))
    assert first_response.status_code == 200, first_response.text
    first = first_response.json()
    assert set(first) == {
        "id", "department", "grade", "kind", "version_no", "status", "source_ref", "updated_at",
    }
    assert first["version_no"] == 1
    assert first["status"] == "published"
    assert set(first["source_ref"]) == SOURCE_REF_KEYS
    assert first["source_ref"]["source_kind"] == "knowledge_version"
    assert first["source_ref"]["source_id"] == version.id
    assert first["source_ref"]["scope"] == "campus"
    assert first["source_ref"]["usable"] is True
    writes = []
    engine = db_session.get_bind()

    def record_rule_write(connection, cursor, statement, parameters, context, executemany):
        normalized = statement.lstrip().upper().replace('"', "")
        if normalized.startswith("UPDATE ACADEMIC_GRADUATION_RULE"):
            writes.append("update")
        elif normalized.startswith("INSERT INTO ACADEMIC_GRADUATION_RULE"):
            writes.append("insert")

    sa.event.listen(engine, "before_cursor_execute", record_rule_write)
    try:
        second_response = _put(client, headers, _body(version.id, rule_json=_rule_json(_requirement(threshold=4))))
    finally:
        sa.event.remove(engine, "before_cursor_execute", record_rule_write)
    assert second_response.status_code == 200, second_response.text
    second = second_response.json()
    assert second["version_no"] == 2
    assert second["status"] == "published"
    assert second["id"] != first["id"]
    assert writes == ["update", "insert"]
    db_session.expire_all()
    rows = db_session.scalars(sa.select(AcademicGraduationRule).order_by(AcademicGraduationRule.version_no)).all()
    assert [(row.version_no, row.status) for row in rows] == [(1, "superseded"), (2, "published")]
    assert isinstance(rows[1].rule_json, str)
    assert json.loads(rows[1].rule_json) == _rule_json(_requirement(threshold=4))


def test_c11_two_independent_branches_have_exact_shapes_and_credit_only_totals(client, db_session, graduation_actor):
    user, headers = graduation_actor
    version = _make_version(db_session, user)
    batch = _make_batch(db_session, user)
    _make_attempt(db_session, user, source_batch_id=batch.id)
    _make_attempt(db_session, user, course="合成英语", credit=2, gpa=2, source_batch_id=batch.id)
    _make_rule(db_session, version, rule_json=_rule_json(
        _requirement("math", threshold=3),
        _requirement("english", courses=["合成英语"], threshold=4),
        _requirement("gpa", kind="gpa_avg", courses=["合成数学", "合成英语"], threshold=3),
    ))
    _make_rule(db_session, version, kind="degree", rule_json=_rule_json(
        _requirement("degree-gpa", kind="gpa_avg", courses=["合成数学", "合成英语"], threshold=2.5),
    ))
    payload = _graduation(client, headers)
    assert payload["student"] == {"department": DEPARTMENT, "grade": GRADE}
    graduation = payload["graduation"]
    assert graduation["status"] == "unmet"
    assert graduation["reason_code"] is None
    assert [(item["id"], item["status"], item["reason_code"], item["required"], item["earned"], item["deficit"]) for item in graduation["items"]] == [
        ("math", "met", None, 3, 3.0, 0.0),
        ("english", "unmet", None, 4, 2.0, 2.0),
        ("gpa", "met", None, 3, 3.0, 0.0),
    ]
    assert graduation["totals"] == {"required": 7, "earned": 5.0, "deficit": 2.0}
    degree = payload["degree"]
    assert degree["status"] == "met"
    assert degree["reason_code"] is None
    assert degree["items"][0]["required"] == 2.5
    assert degree["items"][0]["earned"] == 3.0
    assert degree["items"][0]["deficit"] == 0.0
    assert degree["totals"] == NULL_TOTALS
    for branch in (graduation, degree):
        assert branch["rule"]["version_no"] == 1
        assert branch["rule"]["source_ref"]["source_kind"] == "knowledge_version"
        assert branch["rule"]["source_ref"]["source_id"] == version.id
        assert branch["rule"]["source_ref"]["usable"] is True
        for item in branch["items"]:
            assert isinstance(item["required"], (int, float))
            assert isinstance(item["earned"], (int, float))
            assert isinstance(item["deficit"], (int, float))


def test_c11_g6_total_deficit_uses_total_required_minus_total_earned(client, db_session, graduation_actor):
    user, headers = graduation_actor
    version = _make_version(db_session, user)
    batch = _make_batch(db_session, user)
    _make_attempt(db_session, user, source_batch_id=batch.id)
    _make_attempt(db_session, user, course="合成英语", credit=2, source_batch_id=batch.id)
    _make_rule(db_session, version, rule_json=_rule_json(
        _requirement("math-surplus", threshold=1),
        _requirement("english-deficit", courses=["合成英语"], threshold=3),
    ))
    branch = _graduation(client, headers)["graduation"]
    assert branch["status"] == "unmet"
    assert [item["deficit"] for item in branch["items"]] == [0.0, 1.0]
    assert branch["totals"] == {"required": 4, "earned": 5.0, "deficit": 0.0}


def test_c11_g6_unknown_credit_earned_makes_total_earned_and_deficit_null(client, db_session, graduation_actor):
    user, headers = graduation_actor
    version = _make_version(db_session, user)
    batch = _make_batch(db_session, user)
    _make_attempt(db_session, user, source_batch_id=batch.id)
    _make_attempt(db_session, user, course="合成英语", credit=None, source_batch_id=batch.id)
    _make_rule(db_session, version, rule_json=_rule_json(
        _requirement("known", threshold=3),
        _requirement("missing-credit", courses=["合成英语"], threshold=4),
        _requirement("gpa", kind="gpa_avg", threshold=50),
    ))
    branch = _graduation(client, headers)["graduation"]
    assert branch["status"] == "unknown"
    assert branch["reason_code"] == "rule_indeterminate"
    assert branch["items"][0]["earned"] == 3.0
    assert branch["items"][1] == {
        "id": "missing-credit", "title": "合成要求 missing-credit", "status": "unknown",
        "reason_code": "rule_indeterminate", "required": 4, "earned": None, "deficit": None,
    }
    assert branch["totals"] == {"required": 7, "earned": None, "deficit": None}


@pytest.mark.parametrize("missing_target", ["version", "document"])
@pytest.mark.parametrize("only_gpa", [False, True])
def test_c11_g7_missing_rule_source_is_unknown_with_null_rule_and_expanded_items(
    client, db_session, b01_db_path, graduation_actor, missing_target, only_gpa,
):
    user, headers = graduation_actor
    version = _make_version(db_session, user)
    requirements = [_requirement("gpa", kind="gpa_avg", threshold=3.5)]
    if not only_gpa:
        requirements[:0] = [
            _requirement("credit-one", threshold=4),
            _requirement("credit-two", courses=["合成英语"], threshold=2),
        ]
    rule = _make_rule(db_session, version, rule_json=_rule_json(*requirements))
    rule_id = rule.id
    version_id = version.id
    db_session.rollback()
    with closing(sqlite3.connect(b01_db_path)) as raw:
        if missing_target == "version":
            raw.execute("UPDATE academic_graduation_rule SET source_version_id=? WHERE id=?", (999999, rule_id))
        else:
            raw.execute("UPDATE document_version SET document_id=? WHERE id=?", (999999, version_id))
        raw.commit()
    branch = _graduation(client, headers)["graduation"]
    assert branch["rule"] is None
    _assert_unknown_items(
        branch, "source_blocked", [3.5] if only_gpa else [4, 2, 3.5],
        credit_required=None if only_gpa else 6,
    )


@pytest.mark.parametrize("only_gpa", [False, True])
def test_c11_g9_no_grades_expands_requirements_and_keeps_thresholds(client, db_session, graduation_actor, only_gpa):
    user, headers = graduation_actor
    version = _make_version(db_session, user)
    requirements = [_requirement("gpa", kind="gpa_avg", threshold=3.5)]
    if not only_gpa:
        requirements.insert(0, _requirement("credits", threshold=6))
    _make_rule(db_session, version, rule_json=_rule_json(*requirements))
    branch = _graduation(client, headers)["graduation"]
    assert branch["rule"] is not None
    assert branch["rule"]["source_ref"]["usable"] is True
    _assert_unknown_items(
        branch, "grade_missing", [3.5] if only_gpa else [6, 3.5],
        credit_required=None if only_gpa else 6,
    )


@pytest.mark.parametrize("only_gpa", [False, True])
def test_c11_withdrawn_rule_source_downgrades_to_unknown_before_grade_missing(
    client, db_session, graduation_actor, only_gpa,
):
    user, headers = graduation_actor
    version = _make_version(db_session, user, status="withdrawn")
    requirements = [_requirement("gpa", kind="gpa_avg", threshold=3.5)]
    if not only_gpa:
        requirements.insert(0, _requirement("credits", threshold=6))
    _make_rule(db_session, version, rule_json=_rule_json(*requirements))
    branch = _graduation(client, headers)["graduation"]
    assert branch["rule"]["source_ref"]["usable"] is False
    assert branch["rule"]["source_ref"]["block_reason"] == "source_withdrawn"
    _assert_unknown_items(
        branch, "source_blocked", [3.5] if only_gpa else [6, 3.5],
        credit_required=None if only_gpa else 6,
    )


@pytest.mark.parametrize("department,grade", [("", GRADE), (DEPARTMENT, ""), ("", ""), ("  ", "\t")])
def test_c11_g1_empty_identity_is_returned_unchanged_and_rules_are_missing(client, db_session, department, grade):
    user = _make_user(db_session, department=department, grade=grade)
    headers = _login(client, user)
    version = _make_version(db_session, user)
    for kind in ("graduation", "degree"):
        _make_rule(db_session, version, kind=kind, department=department, grade=grade)
    payload = _graduation(client, headers)
    assert payload["student"] == {"department": department, "grade": grade}
    for kind in ("graduation", "degree"):
        assert payload[kind]["status"] == "unknown"
        assert payload[kind]["reason_code"] == "rule_missing"
        assert payload[kind]["rule"] is None
        assert payload[kind]["items"] == []
        assert payload[kind]["totals"] == NULL_TOTALS


def test_c11_unlinked_effective_grade_source_is_unknown_with_credit_threshold(client, db_session, graduation_actor):
    user, headers = graduation_actor
    version = _make_version(db_session, user)
    _make_rule(db_session, version)
    _make_attempt(db_session, user)
    branch = _graduation(client, headers)["graduation"]
    assert branch["rule"]["source_ref"]["usable"] is True
    _assert_unknown_items(branch, "source_blocked", [3], credit_required=3)


@pytest.mark.parametrize("status", ["superseded", "withdrawn"])
def test_c11_rules_that_are_not_published_do_not_apply(client, db_session, graduation_actor, status):
    user, headers = graduation_actor
    version = _make_version(db_session, user)
    _make_rule(db_session, version, status=status)
    branch = _graduation(client, headers)["graduation"]
    assert branch["status"] == "unknown"
    assert branch["reason_code"] == "rule_missing"
    assert branch["rule"] is None
    assert branch["items"] == []
    assert branch["totals"] == NULL_TOTALS


@pytest.mark.parametrize("field,value", [
    ("department", ""), ("department", "x" * 65), ("department", None),
    ("department", True), ("department", 2022),
    ("grade", ""), ("grade", "x" * 17), ("grade", None), ("grade", []),
    ("kind", "unknown"), ("kind", ""), ("kind", None), ("kind", True),
    ("source_version_id", 0), ("source_version_id", -1),
    ("source_version_id", True), ("source_version_id", 1.5),
    ("source_version_id", "1"), ("source_version_id", None),
    ("rule_json", "{}"), ("rule_json", []), ("rule_json", None),
])
def test_c12_put_rejects_invalid_five_key_body_values(client, db_session, field, value):
    from app.db.models import AcademicGraduationRule

    admin = _make_user(db_session, "b102_invalid_rule_admin", role="admin")
    headers = _login(client, admin)
    version = _make_version(db_session, admin)
    body = _body(version.id)
    body[field] = value
    response = _put(client, headers, body)
    _assert_error(response, 422, "VALIDATION_ERROR")
    assert db_session.scalar(sa.select(sa.func.count()).select_from(AcademicGraduationRule)) == 0


@pytest.mark.parametrize("field", ["department", "grade", "kind", "source_version_id", "rule_json"])
def test_c12_put_rejects_each_missing_body_key(client, db_session, field):
    admin = _make_user(db_session, "b102_missing_rule_key_admin", role="admin")
    headers = _login(client, admin)
    version = _make_version(db_session, admin)
    body = _body(version.id)
    del body[field]
    _assert_error(_put(client, headers, body), 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("extra", [{"version_no": 99}, {"status": "published"}, {"id": 1}, {"extra": "not-declared"}])
def test_c12_put_rejects_extra_body_keys_and_client_assigned_versions(client, db_session, extra):
    admin = _make_user(db_session, "b102_extra_rule_key_admin", role="admin")
    headers = _login(client, admin)
    version = _make_version(db_session, admin)
    _assert_error(_put(client, headers, _body(version.id, **extra)), 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("body", [[], "not-an-object", None, True, 1])
def test_c12_put_rejects_non_object_request_body(client, db_session, body):
    admin = _make_user(db_session, "b102_body_shape_admin", role="admin")
    headers = _login(client, admin)
    response = client.put(
        f"{API}/admin/academics/rules", headers={**headers, "Content-Type": "application/json"},
        content=json.dumps(body),
    )
    _assert_error(response, 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("case", [
    "top-extra", "requirement-extra", "empty-courses", "duplicate-id", "title-too-long",
    "unknown-operator", "credit-with-gpa", "gpa-without-threshold", "bool-credit",
    "long-course", "bool-gpa", "non-null-pass-score", "empty-requirements",
])
def test_c12_put_strictly_validates_nested_rule_json(client, db_session, case):
    from app.db.models import AcademicGraduationRule

    admin = _make_user(db_session, "b102_nested_rule_admin", role="admin")
    headers = _login(client, admin)
    version = _make_version(db_session, admin)
    rule_json = _rule_json()
    requirement = rule_json["requirements"][0]
    if case == "top-extra":
        rule_json["extra"] = True
    elif case == "requirement-extra":
        requirement["extra"] = True
    elif case == "empty-courses":
        requirement["courses"] = []
    elif case == "duplicate-id":
        rule_json["requirements"].append(dict(requirement))
    elif case == "title-too-long":
        requirement["title"] = "长" * 65
    elif case == "unknown-operator":
        requirement["kind"] = "score_sum"
    elif case == "credit-with-gpa":
        requirement["min_gpa"] = 3
    elif case == "gpa-without-threshold":
        requirement["kind"] = "gpa_avg"
        requirement["min_credit"] = None
        requirement["min_gpa"] = None
    elif case == "bool-credit":
        requirement["min_credit"] = True
    elif case == "long-course":
        requirement["courses"] = ["长" * 65]
    elif case == "bool-gpa":
        requirement["kind"] = "gpa_avg"
        requirement["min_credit"] = None
        requirement["min_gpa"] = True
    elif case == "non-null-pass-score":
        requirement["pass_score"] = 60
    elif case == "empty-requirements":
        rule_json["requirements"] = []
    _assert_error(_put(client, headers, _body(version.id, rule_json=rule_json)), 422, "VALIDATION_ERROR")
    assert db_session.scalar(sa.select(sa.func.count()).select_from(AcademicGraduationRule)) == 0


@pytest.mark.parametrize("source_case", [
    "missing", "personal", "other-personal", "withdrawn", "future", "expired",
    "draft", "document-deleted",
])
def test_c12_rule_source_must_be_existing_usable_campus_version(client, db_session, source_case):
    from app.db.models import AcademicGraduationRule

    admin = _make_user(db_session, "b102_source_rule_admin", role="admin")
    headers = _login(client, admin)
    owner = admin
    kwargs = {}
    if source_case in ("personal", "other-personal"):
        kwargs["scope"] = "personal"
        kwargs["status"] = "ready"
        if source_case == "other-personal":
            owner = _make_user(db_session, "b102_private_rule_owner")
    elif source_case == "withdrawn":
        kwargs["status"] = "withdrawn"
    elif source_case == "future":
        kwargs["effective_at"] = date(2026, 11, 21)
    elif source_case == "expired":
        kwargs["expires_at"] = date(2026, 11, 19)
    elif source_case == "draft":
        kwargs["status"] = "draft"
    elif source_case == "document-deleted":
        kwargs["document_status"] = "deleted"
    version_id = 999999 if source_case == "missing" else _make_version(db_session, owner, **kwargs).id
    _assert_error(_put(client, headers, _body(version_id)), 422, "RULE_SOURCE_UNUSABLE")
    assert db_session.scalar(sa.select(sa.func.count()).select_from(AcademicGraduationRule)) == 0


def test_c12_owner_can_publish_rules(client, db_session, graduation_actor):
    from app.db.models import AcademicGraduationRule

    user, headers = graduation_actor
    version = _make_version(db_session, user)
    assert _put(client, headers, _body(version.id)).status_code == 200
    assert db_session.scalar(sa.select(sa.func.count()).select_from(AcademicGraduationRule)) == 1


def test_c12_campus_source_effective_and_expiry_dates_are_inclusive(client, db_session):
    admin = _make_user(db_session, "b102_source_date_admin", role="admin")
    headers = _login(client, admin)
    version = _make_version(
        db_session, admin, effective_at=date(2026, 11, 20), expires_at=date(2026, 11, 20),
    )
    response = _put(client, headers, _body(version.id))
    assert response.status_code == 200, response.text
    assert response.json()["source_ref"]["usable"] is True


def test_c12_bad_source_replacement_leaves_existing_publication_unchanged(client, db_session):
    from app.db.models import AcademicGraduationRule

    admin = _make_user(db_session, "b102_replacement_source_admin", role="admin")
    headers = _login(client, admin)
    version = _make_version(db_session, admin)
    first = _put(client, headers, _body(version.id))
    assert first.status_code == 200, first.text
    _assert_error(_put(client, headers, _body(999999)), 422, "RULE_SOURCE_UNUSABLE")
    db_session.expire_all()
    rows = db_session.scalars(sa.select(AcademicGraduationRule)).all()
    assert [(row.id, row.version_no, row.status, row.source_version_id) for row in rows] == [
        (first.json()["id"], 1, "published", version.id),
    ]


def test_c12_insert_failure_rolls_back_superseded_status_and_leaves_no_new_version(client, db_session):
    from app.db.models import AcademicGraduationRule

    admin = _make_user(db_session, "b102_rollback_rule_admin", role="admin")
    headers = _login(client, admin)
    version = _make_version(db_session, admin)
    body = _body(version.id)
    first = _put(client, headers, body)
    assert first.status_code == 200, first.text
    first_id = first.json()["id"]
    before = db_session.execute(sa.select(AcademicGraduationRule.__table__)).all()
    db_session.rollback()
    observed = []
    engine = db_session.get_bind()

    def fail_rule_insert(connection, cursor, statement, parameters, context, executemany):
        normalized = statement.lstrip().upper().replace('"', "")
        if normalized.startswith("INSERT INTO ACADEMIC_GRADUATION_RULE"):
            observed.append(connection.exec_driver_sql(
                "SELECT status FROM academic_graduation_rule WHERE id=?", (first_id,),
            ).scalar_one())
            raise RuntimeError("synthetic graduation rule insertion failure")

    sa.event.listen(engine, "before_cursor_execute", fail_rule_insert)
    try:
        try:
            response = _put(client, headers, _body(body["source_version_id"], rule_json=_rule_json(_requirement(threshold=7))))
        except RuntimeError as exc:
            assert "synthetic graduation rule insertion failure" in str(exc)
        else:
            assert response.status_code >= 500, response.text
    finally:
        sa.event.remove(engine, "before_cursor_execute", fail_rule_insert)
    assert observed == ["superseded"]
    db_session.rollback()
    db_session.expire_all()
    assert db_session.execute(sa.select(AcademicGraduationRule.__table__)).all() == before
    retry = _put(client, headers, body)
    assert retry.status_code == 200, retry.text
    assert retry.json()["version_no"] == 2


def test_c12_version_uses_group_maximum_and_other_groups_remain_published(client, db_session):
    from app.db.models import AcademicGraduationRule

    admin = _make_user(db_session, "b102_rule_history_admin", role="admin")
    headers = _login(client, admin)
    version = _make_version(db_session, admin)
    _make_rule(db_session, version, version_no=1, status="superseded")
    _make_rule(db_session, version, version_no=4, status="withdrawn")
    other_kind = _make_rule(db_session, version, kind="degree")
    other_department = _make_rule(db_session, version, department="另一合成学院")
    response = _put(client, headers, _body(version.id))
    assert response.status_code == 200, response.text
    assert response.json()["version_no"] == 5
    db_session.expire_all()
    assert db_session.get(AcademicGraduationRule, other_kind.id).status == "published"
    assert db_session.get(AcademicGraduationRule, other_department.id).status == "published"

