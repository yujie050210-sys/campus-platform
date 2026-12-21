"""B13-1a frozen migration and privacy contracts on private synthetic databases."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.auth.service import hash_password
from app.core import migrations as migration_service
from app.core.migrations import SchemaMismatchError, ensure_current
from app.db import models
from app.privacy import routes as privacy_routes
from backend.tests.test_academic_migrations import (
    _business_tables,
    _columns,
    _engine,
    _ensure_current,
    _upgrade_to,
    _version,
)

API = "/api/v1"
ORIGIN = "http://127.0.0.1:8000"
PASSWORD = "b13-tracks-synthetic-password"
HEAD_REVISION = "0015_remove_community"
REV_0007 = getattr(migration_service, "REV_0007", "0007_academic_graduation_rules")
MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"
EXPORT_KEYS = {
    "exported_at", "profile", "plans", "tasks", "focus_sessions", "checkins",
    "personal_documents", "conversations", "messages", "course_meetings",
    "grade_attempts", "academic_import_batches", "track_targets",
    "personal_wiki_pages",
}
TARGET_KEYS = {"track_kind", "target_json", "updated_at"}


def _track_model(name: str):
    model = getattr(models, name, None)
    assert model is not None, f"B13-1a model {name} has not been registered"
    return model


def _seed_raw_user(raw, user_id: int) -> None:
    raw.execute(
        "INSERT INTO user (id, username, password_hash, role, display_name, department, "
        "grade, status, created_at) VALUES (?, ?, 'synthetic-hash', 'student', "
        "'Synthetic track student', '', '', 'active', '2026-11-20 00:00:00')",
        (user_id, f"b13_track_raw_{user_id}"),
    )


def _insert_raw_target(raw, user_id, track_kind: str, *, target_json: str = "{}") -> None:
    raw.execute(
        "INSERT INTO track_target (user_id, track_kind, target_json, created_at, updated_at) "
        "VALUES (?, ?, ?, '2026-11-20 00:00:00', '2026-11-20 00:00:00')",
        (user_id, track_kind, target_json),
    )


def _make_user(db, username: str):
    user = models.User(
        username=username,
        password_hash=hash_password(PASSWORD),
        role="student",
        display_name="Synthetic track student",
        department="Synthetic department",
        grade="2026",
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(user)
    db.commit()
    return user


def _login(client, username: str) -> dict[str, str]:
    from tests.owner_support import login_headers
    return login_headers(client, username)


def _make_public_rule(db):
    school_rule = _track_model("TrackSchoolRule")
    document = models.Document(
        title="Synthetic public admissions rules", scope="campus", status="active",
    )
    db.add(document)
    db.flush()
    version = models.DocumentVersion(
        document_id=document.id,
        version_no=1,
        status="published",
        file_name="synthetic-track-rules.txt",
        file_hash="c" * 64,
        publisher="Synthetic admissions office",
    )
    db.add(version)
    db.flush()
    rule = school_rule(
        school_name="Synthetic public university",
        major_name="Synthetic major",
        source_version_id=version.id,
    )
    db.add(rule)
    db.commit()
    return rule, version


def test_01_head_creates_both_track_tables_and_exactly_37_business_tables(tmp_path: Path):
    path = tmp_path / "tracks-head.db"
    result = _ensure_current(path)
    assert (result.action, result.revision, result.tables) == ("created", HEAD_REVISION, 45)
    tables = set(_business_tables(path))
    assert len(tables) == 45
    assert {"track_target", "track_school_rule"} <= tables
    assert _version(path) == HEAD_REVISION


def test_02_known_revisions_is_nine_tuple_with_explicit_0007():
    assert getattr(migration_service, "REV_0007", None) == "0007_academic_graduation_rules"
    assert isinstance(migration_service._KNOWN_REVISIONS, tuple)
    assert migration_service._KNOWN_REVISIONS == (
        "0001_baseline",
        "0002_transaction_foundation",
        "0003_task_planned_start_time",
        "0004_academic_import",
        "0005_academic_calendar_schedule",
        "0006_academic_source_provenance",
        "0007_academic_graduation_rules",
        "0008_track_targets",
        "0009_m1_foundation",
        "0010_m2a_rag_ingestion",
        "0011_m2b_hybrid_rag",
        "0012_m3b_notifications",
        "0013_m3d_personal_wiki",
        "0014_m4b_community",
        "0015_remove_community",
    )


def test_03_target_owner_kind_is_unique_and_owner_is_required(tmp_path: Path):
    path = tmp_path / "tracks-unique.db"
    assert _ensure_current(path).tables == 45
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        _seed_raw_user(raw, 101)
        _seed_raw_user(raw, 102)
        _insert_raw_target(raw, 101, "kaoyan")
        _insert_raw_target(raw, 101, "cert")
        _insert_raw_target(raw, 102, "kaoyan")
        raw.commit()
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            _insert_raw_target(raw, 101, "kaoyan", target_json='{"duplicate":true}')
        raw.rollback()
        info = {row[1]: row for row in raw.execute('PRAGMA table_info("track_target")')}
        assert info["user_id"][3] == 1
        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL constraint failed: track_target.user_id"):
            _insert_raw_target(raw, None, "competition")
        raw.rollback()
        assert raw.execute("SELECT COUNT(*) FROM track_target").fetchone()[0] == 3


def test_04_target_kind_check_accepts_three_values_and_rejects_other_values(tmp_path: Path):
    path = tmp_path / "tracks-kind.db"
    assert _ensure_current(path).tables == 45
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        _seed_raw_user(raw, 101)
        for track_kind in ("kaoyan", "competition", "cert"):
            _insert_raw_target(raw, 101, track_kind)
        raw.commit()
        for invalid_kind in ("", "other", "KAOYAN", "kaoyan "):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                _insert_raw_target(raw, 101, invalid_kind)
            raw.rollback()
        assert {
            row[0] for row in raw.execute("SELECT track_kind FROM track_target")
        } == {"kaoyan", "competition", "cert"}


def test_05_user_delete_cascades_targets_and_preserves_other_users_targets(tmp_path: Path):
    path = tmp_path / "tracks-cascade.db"
    assert _ensure_current(path).tables == 45
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        _seed_raw_user(raw, 101)
        _seed_raw_user(raw, 102)
        for track_kind in ("kaoyan", "competition", "cert"):
            _insert_raw_target(raw, 101, track_kind)
        _insert_raw_target(raw, 102, "cert")
        raw.commit()
        assert raw.execute("SELECT COUNT(*) FROM track_target WHERE user_id=101").fetchone()[0] == 3
        raw.execute("DELETE FROM user WHERE id=101")
        raw.commit()
        assert raw.execute("SELECT user_id, track_kind FROM track_target").fetchall() == [(102, "cert")]
        assert raw.execute("SELECT id FROM user WHERE id=102").fetchone() == (102,)
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []


def test_06_school_rule_has_no_user_or_scope_and_requires_source_version(tmp_path: Path):
    path = tmp_path / "tracks-school-schema.db"
    assert _ensure_current(path).tables == 45
    with closing(sqlite3.connect(path)) as raw:
        info = {row[1]: row for row in raw.execute('PRAGMA table_info("track_school_rule")')}
        assert "user_id" not in info
        assert "scope" not in info
        assert info["source_version_id"][3] == 1
        assert info["retest_line"][3] == 0
        assert info["admission_ratio"][3] == 0
        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL constraint failed: track_school_rule.source_version_id"):
            raw.execute(
                "INSERT INTO track_school_rule (school_name, major_name, exam_subject, "
                "source_version_id, updated_at) VALUES ('Synthetic school', 'Synthetic major', "
                "'', NULL, '2026-11-20 00:00:00')"
            )


def test_07_school_rule_restricts_deletion_of_referenced_document_version(tmp_path: Path):
    path = tmp_path / "tracks-restrict.db"
    assert _ensure_current(path).tables == 45
    engine = _engine(path)
    try:
        with Session(engine) as db:
            rule, version = _make_public_rule(db)
            rule_id, version_id = rule.id, version.id
            assert rule.retest_line is None
            assert rule.admission_ratio is None
        with closing(sqlite3.connect(path)) as raw:
            raw.execute("PRAGMA foreign_keys=ON")
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
                raw.execute("DELETE FROM document_version WHERE id=?", (version_id,))
            raw.rollback()
            assert raw.execute("SELECT id FROM document_version WHERE id=?", (version_id,)).fetchone() == (version_id,)
            assert raw.execute("SELECT source_version_id FROM track_school_rule WHERE id=?", (rule_id,)).fetchone() == (version_id,)
            raw.execute("DELETE FROM track_school_rule WHERE id=?", (rule_id,))
            raw.execute("DELETE FROM document_version WHERE id=?", (version_id,))
            raw.commit()
            assert raw.execute("SELECT id FROM document_version WHERE id=?", (version_id,)).fetchone() is None
            assert raw.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        engine.dispose()


def test_08_real_0007_database_upgrades_to_0008_and_retains_existing_data(tmp_path: Path):
    path = tmp_path / "tracks-upgrade.db"
    _upgrade_to(path, REV_0007)
    assert _version(path) == REV_0007
    old_tables = set(_business_tables(path))
    assert len(old_tables) == 35
    with closing(sqlite3.connect(path)) as raw:
        _seed_raw_user(raw, 101)
        raw.commit()
    result = _ensure_current(path)
    assert (result.action, result.revision, result.tables) == ("upgraded", HEAD_REVISION, 45)
    assert _version(path) == HEAD_REVISION
    assert set(_business_tables(path)) == (old_tables | {"track_target", "track_school_rule", "school", "user_preference", "user_llm_setting", "sync_op_log", "document_section", "document_cross_ref", "retrieval_ticket_use", "user_notification", 'personal_wiki_page', 'personal_wiki_source', 'wiki_compile_task', 'feed_share', 'citation_click_log', 'eval_candidate', }) - {'feed_share', 'chat_room', 'chat_message', 'chat_report', 'chat_restriction', 'room_event'}
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("SELECT username FROM user WHERE id=101").fetchone() == ("b13_track_raw_101",)
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []


def test_09_drifted_0007_database_is_rejected_without_version_or_schema_writes(tmp_path: Path):
    path = tmp_path / "tracks-drift.db"
    _upgrade_to(path, REV_0007)
    assert _version(path) == REV_0007
    assert len(_business_tables(path)) == 35
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("ALTER TABLE study_task ADD COLUMN drift_probe TEXT")
        raw.commit()
        before_master = raw.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
    before = {table: _columns(path, table) for table in _business_tables(path)}
    engine = _engine(path)
    try:
        with engine.connect() as connection:
            with pytest.raises(SchemaMismatchError):
                ensure_current(connection)
    finally:
        engine.dispose()
    assert _version(path) == REV_0007
    assert "track_target" not in _business_tables(path)
    assert "track_school_rule" not in _business_tables(path)
    after = {table: _columns(path, table) for table in _business_tables(path)}
    assert after == before
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall() == before_master


def test_10_privacy_export_has_13_keys_and_only_owners_target_whitelist(client, db_session):
    track_target = _track_model("TrackTarget")
    owner = _make_user(db_session, "b13_tracks_export_owner")
    other = _make_user(db_session, "b13_tracks_export_other")
    db_session.add_all([
        track_target(
            user_id=owner.id, track_kind="kaoyan", target_json='{"school":"Owner target"}',
            updated_at=datetime(2026, 11, 20, 1, 2, 3),
        ),
        track_target(
            user_id=other.id, track_kind="cert", target_json='{"private":"Other target"}',
        ),
    ])
    db_session.commit()
    rule, _ = _make_public_rule(db_session)
    rule_id = rule.id
    headers = _login(client, owner.username)
    response = client.get(f"{API}/privacy/export", headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert privacy_routes._EXPORT_TOP_LEVEL == EXPORT_KEYS
    assert len(payload) == 14
    assert set(payload) == EXPORT_KEYS
    assert len(payload["track_targets"]) == 1
    assert set(payload["track_targets"][0]) == TARGET_KEYS
    assert payload["track_targets"] == [{
        "track_kind": "kaoyan",
        "target_json": '{"school":"Owner target"}',
        "updated_at": "2026-11-20T01:02:03Z",
    }]
    assert "Other target" not in response.text
    assert "Synthetic public university" not in response.text
    assert "track_school_rules" not in payload
    db_session.expire_all()
    assert db_session.get(_track_model("TrackSchoolRule"), rule_id) is not None


def test_11_study_privacy_delete_removes_targets_without_scope_or_removed_key_changes(client, db_session):
    track_target = _track_model("TrackTarget")
    owner = _make_user(db_session, "b13_tracks_delete_owner")
    other = _make_user(db_session, "b13_tracks_delete_other")
    for track_kind in ("kaoyan", "competition", "cert"):
        db_session.add(track_target(user_id=owner.id, track_kind=track_kind))
    db_session.add(track_target(user_id=other.id, track_kind="cert", target_json='{"keep":true}'))
    db_session.commit()
    rule, _ = _make_public_rule(db_session)
    owner_id, other_id, rule_id = owner.id, other.id, rule.id
    headers = _login(client, owner.username)
    assert privacy_routes.DELETE_SCOPES == frozenset({
        "personal_documents", "conversations", "study", "academics",
    })
    assert len(privacy_routes.DELETE_SCOPES) == 4
    response = client.post(
        f"{API}/privacy/delete-request",
        headers=headers,
        json={"confirm": True, "scopes": ["study"]},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["scopes"] == ["study"]
    assert payload["removed"] == {"study": 3}
    db_session.expire_all()
    assert db_session.scalar(
        sa.select(sa.func.count()).select_from(track_target).where(track_target.user_id == owner_id)
    ) == 0
    assert db_session.scalar(
        sa.select(sa.func.count()).select_from(track_target).where(track_target.user_id == other_id)
    ) == 1
    assert db_session.get(_track_model("TrackSchoolRule"), rule_id) is not None
    exported = client.get(f"{API}/privacy/export", headers=headers)
    assert exported.status_code == 200, exported.text
    assert exported.json()["track_targets"] == []


def test_12_migration_file_set_includes_0008_and_preserves_all_seven_predecessors():
    assert {path.name for path in (MIGRATIONS_DIR / "versions").glob("*.py")} == {
        "0001_baseline.py",
        "0002_transaction_foundation.py",
        "0003_task_planned_start_time.py",
        "0004_academic_import.py",
        "0005_academic_calendar_schedule.py",
        "0006_academic_source_provenance.py",
        "0007_academic_graduation_rules.py",
        "0008_track_targets.py", "0009_m1_foundation.py", "0010_m2a_rag_ingestion.py", "0011_m2b_hybrid_rag.py", "0012_m3b_notifications.py",
        "0013_m3d_personal_wiki.py", "0014_m4b_community_and_observability.py", "0015_remove_community.py",
    }
