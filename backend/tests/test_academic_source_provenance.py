"""B10-1 c1/c2/c3/c4/c5/c9/c10: synthetic academic source provenance."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.academics import service
from app.auth.service import hash_password
from app.core.migrations import ensure_current
from app.db.models import (
    AcademicImportBatch,
    AcademicImportRecord,
    CourseMeeting,
    GradeAttempt,
    MutationRecord,
    User,
)

API = "/api/v1"
ORIGIN = "http://127.0.0.1:8000"
PASSWORD = "b10-source-synthetic-password"
TERM = "2025-2026-1"
PREVIOUS_REVISION = "0005_academic_calendar_schedule"
HEAD_REVISION = "0015_remove_community"
MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"
OLD_MIGRATION_SHA256 = {
    "0001_baseline.py": "3d2edd94d5e0ed36048f1f3ad71e24a6ad21eb591bf4a8df9f81f5f2229b17dc",
    "0002_transaction_foundation.py": "92460217dfa448728b0d5bc9912b7cd79fded3277be25b98d25460262b38c476",
    "0003_task_planned_start_time.py": "032fd474fe7293a953cc8d0dde2c2b641a533c3cecdd2916bbf1ec96333c757e",
    "0004_academic_import.py": "45782690edda953baac2ab75e0105d9c3614001a600957eed0cf64097474f7e0",
    "0005_academic_calendar_schedule.py": "a18f38ac059b4e5321addf796d8596c992e69099ce43de87fe19118023679e2e",
}
SOURCE_REF_KEYS = [
    "source_kind", "source_id", "label", "scope", "publisher", "source_url",
    "file_name", "file_sha256", "captured_at", "effective_at", "expires_at",
    "usable", "availability_status", "block_reason",
]
EXPORT_KEYS = {
    "exported_at", "profile", "plans", "tasks", "focus_sessions", "checkins",
    "personal_documents", "conversations", "messages", "course_meetings",
    "grade_attempts", "academic_import_batches", "track_targets",
    "personal_wiki_pages",
}
BATCH_EXPORT_KEYS = {
    "id", "kind", "term", "scope", "source_profile", "source_format",
    "source_file_sha256", "source_file_name", "status", "created_at",
}


def _make_user(db, username: str, *, user_id: int | None = None) -> User:
    user = User(
        username=username,
        password_hash=hash_password(PASSWORD),
        role="student",
        display_name="合成来源学生",
        department="合成学院",
        grade="2026级",
        status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    if user_id is not None:
        user.id = user_id
    db.add(user)
    db.commit()
    return user


def _login(client, username: str) -> dict[str, str]:
    from tests.owner_support import login_headers
    return login_headers(client, username)


@pytest.fixture
def source_actor(client, db_session, monkeypatch):
    monkeypatch.setattr(service, "_now_naive", lambda: datetime(2026, 11, 20, 1, 0))
    user = _make_user(db_session, "b10_source_synthetic", user_id=9009)
    return user, _login(client, user.username)


def _meta(*, kind="schedule", source_format="csv", scope="partial") -> dict:
    return {
        "kind": kind,
        "term": TERM,
        "source_profile": "p1_template",
        "source_format": source_format,
        "scope": scope,
    }


def _schedule_record() -> dict:
    return {
        "course_name": "B08 table sample", "teacher": "Teacher", "location": "A101",
        "weekday": 1, "section_start": 1, "section_end": 2,
        "weeks": [1, 2, 3], "term": TERM,
    }


def _grade_record() -> dict:
    return {
        "course_name": "合成来源成绩", "course_kind": "必修", "credit": "2",
        "score_raw": "90", "gpa": "4.0", "attempt_key": "default", "term": TERM,
    }


def _schedule_csv() -> bytes:
    return b"\xef\xbb\xbf" + (
        "课程名称,星期,节次,周次,教师,上课地点\r\n"
        "B08 table sample,1,1-2,1-3,Teacher,A101\r\n"
    ).encode("utf-8")


def _multipart_preview(client, headers, data: bytes, *, filename="synthetic.csv", meta=None):
    boundary = b"b10-synthetic-provenance-boundary"
    body = (
        b"--" + boundary + b'\r\nContent-Disposition: form-data; name="meta"\r\n\r\n'
        + json.dumps(_meta() if meta is None else meta, ensure_ascii=False).encode("utf-8")
        + b"\r\n--" + boundary
        + b'\r\nContent-Disposition: form-data; name="file"; filename="'
        + filename.encode("latin-1")
        + b'"\r\nContent-Type: application/octet-stream\r\n\r\n'
        + data + b"\r\n--" + boundary + b"--\r\n"
    )
    return client.post(
        f"{API}/academics/imports",
        headers={**headers, "Content-Type": f"multipart/form-data; boundary={boundary.decode('ascii')}"},
        content=body,
    )


def _json_preview(client, headers, *, kind="schedule", scope="partial"):
    record = _schedule_record() if kind == "schedule" else _grade_record()
    return client.post(
        f"{API}/academics/imports",
        headers=headers,
        json={**_meta(kind=kind, source_format="json", scope=scope), "records": [record]},
    )


def _commit(client, headers, batch: dict, *, key: str) -> dict:
    response = client.post(
        f"{API}/academics/imports/{batch['batch_id']}/commit",
        headers=headers,
        json={
            "expected_revision": batch["base_revision"],
            "preview_hash": batch["preview_hash"],
            "idempotency_key": key,
            "explicit_confirmation": True,
            "scope": batch["scope"],
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _batch(db, batch_id: int) -> AcademicImportBatch:
    db.expire_all()
    row = db.get(AcademicImportBatch, batch_id)
    assert row is not None
    return row


def _source(client, headers, batch_id: int) -> dict:
    response = client.get(f"{API}/sources/academic_batch/{batch_id}", headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    assert list(result) == SOURCE_REF_KEYS
    return result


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


def test_c1_head_chain_and_0001_through_0005_bytes_are_unchanged():
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == [HEAD_REVISION]
    assert scripts.get_revision(HEAD_REVISION).down_revision == "0014_m4b_community"
    for name, expected in OLD_MIGRATION_SHA256.items():
        assert hashlib.sha256((MIGRATIONS_DIR / "versions" / name).read_bytes()).hexdigest() == expected


def test_c1_ensure_current_upgrades_0005_and_downgrade_restores_34_table_structure(tmp_path):
    assert sqlite3.sqlite_version_info >= (3, 35, 0)
    path = tmp_path / "academic-source-migration.sqlite3"
    _migrate(path, PREVIOUS_REVISION)
    with closing(sqlite3.connect(path)) as raw:
        old_tables = _business_tables(raw)
        assert len(old_tables) == 34
        old_columns = raw.execute('PRAGMA table_info("academic_import_batch")').fetchall()
        old_indexes = raw.execute('PRAGMA index_list("academic_import_batch")').fetchall()
        raw.execute(
            "INSERT INTO user (id,username,password_hash,role,display_name,department,"
            "grade,status,created_at) VALUES "
            "(9010,'b10_migration','synthetic','student','synthetic','synthetic',"
            "'2026','active','2026-11-20 00:00:00')"
        )
        raw.execute(
            "INSERT INTO academic_import_batch (id,user_id,kind,source_profile,source_format,"
            "term,scope,status,preview_hash,adapter_version,base_revision,result_revision,"
            "identity_status,created_at,expires_at) VALUES "
            "(71,9010,'schedule','p1_template','csv','2025-2026-1','partial','previewed',"
            "?,'p1-v1',0,NULL,'user_attested','2026-11-20 00:00:00','2026-11-20 00:30:00')",
            ("a" * 64,),
        )
        raw.commit()
        old_rows = raw.execute("SELECT * FROM academic_import_batch").fetchall()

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
        columns = raw.execute('PRAGMA table_info("academic_import_batch")').fetchall()
        assert columns[:len(old_columns)] == old_columns
        assert [column[1] for column in columns[len(old_columns):]] == [
            "source_file_sha256", "source_file_name",
        ]
        by_name = {column[1]: column for column in columns}
        assert by_name["source_file_sha256"][2:5] == ("VARCHAR(64)", 0, None)
        assert by_name["source_file_name"][2:5] == ("VARCHAR(255)", 0, None)
        assert raw.execute('PRAGMA index_list("academic_import_batch")').fetchall() == old_indexes
        assert raw.execute(
            "SELECT source_file_sha256,source_file_name FROM academic_import_batch"
        ).fetchall() == [(None, None)]
        original_projection = ",".join(f'"{column[1]}"' for column in old_columns)
        assert raw.execute(f"SELECT {original_projection} FROM academic_import_batch").fetchall() == old_rows
        raw.execute(
            "UPDATE academic_import_batch SET source_file_sha256=?,source_file_name=? WHERE id=71",
            ("b" * 64, "synthetic.csv"),
        )
        raw.commit()

    _migrate(path, PREVIOUS_REVISION, downgrade=True)
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("SELECT version_num FROM alembic_version").fetchone() == (PREVIOUS_REVISION,)
        assert _business_tables(raw) == old_tables
        assert raw.execute('PRAGMA table_info("academic_import_batch")').fetchall() == old_columns
        assert raw.execute('PRAGMA index_list("academic_import_batch")').fetchall() == old_indexes
        assert raw.execute("SELECT * FROM academic_import_batch").fetchall() == old_rows
        assert raw.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize(
    "filename, expected",
    [
        ("/synthetic/path/source.csv", "source.csv"),
        ("C:\\synthetic\\path\\source.csv", "source.csv"),
        ("C:\\synthetic/mixed\\  source.CSV  ", "source.CSV"),
        ("/synthetic/  \t  ", None),
        ("", None),
        ("/synthetic/" + "a" * 260 + ".csv", "a" * 255),
        ("/synthetic/  résumé-µ.CSV  ", "résumé-µ.CSV"),
    ],
    ids=["slash", "backslash", "mixed-strip", "whitespace-empty", "empty", "truncate", "unicode"],
)
def test_c2_multipart_persists_exact_uploaded_bytes_and_clean_basename(
    client, source_actor, db_session, filename, expected
):
    _, headers = source_actor
    data = _schedule_csv()
    response = _multipart_preview(client, headers, data, filename=filename)
    assert response.status_code == 200, response.text
    row = _batch(db_session, response.json()["batch_id"])
    assert row.source_file_sha256 == hashlib.sha256(data).hexdigest()
    assert len(row.source_file_sha256) == 64
    assert set(row.source_file_sha256) <= set("0123456789abcdef")
    assert row.source_file_name == expected


@pytest.mark.parametrize("carrier", ["canonical-records", "raw-text"])
def test_c3_application_json_leaves_both_source_file_columns_null(
    client, source_actor, db_session, carrier
):
    _, headers = source_actor
    if carrier == "canonical-records":
        response = _json_preview(client, headers)
    else:
        response = client.post(
            f"{API}/academics/imports",
            headers=headers,
            json={**_meta(), "raw_text": _schedule_csv().decode("utf-8-sig")},
        )
    assert response.status_code == 200, response.text
    row = _batch(db_session, response.json()["batch_id"])
    assert row.source_file_sha256 is None
    assert row.source_file_name is None


def test_c4_preview_hash_is_exact_old_b08_hash_independent_of_file_name_and_bytes(
    client, source_actor, db_session
):
    _, headers = source_actor
    dto = {
        "course_name": "B08 table sample", "teacher": "Teacher", "location": "A101",
        "weekday": 1, "section_start": 1, "section_end": 2,
        "weeks": [1, 2, 3], "term": TERM,
        "record_key": 's|["2025-2026-1","B08 table sample",1,1,"1,2,3"]',
    }
    old_payload = {
        "user_id": 9009, "kind": "schedule", "term": TERM, "scope": "partial",
        "source_profile": "p1_template", "source_format": "csv",
        "identity_status": "user_attested", "adapter_version": "p1-v1",
        "base_revision": 0, "records": [dto],
    }
    old_hash = hashlib.sha256(json.dumps(
        old_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()
    data = _schedule_csv()
    other_bytes = data[3:].replace(b"\r\n", b"\n")
    responses = [
        _multipart_preview(client, headers, data, filename="first.csv"),
        _multipart_preview(client, headers, data, filename="renamed.CSV"),
        _multipart_preview(client, headers, other_bytes, filename=""),
        client.post(
            f"{API}/academics/imports", headers=headers,
            json={**_meta(), "raw_text": data.decode("utf-8-sig")},
        ),
    ]
    for response in responses:
        assert response.status_code == 200, response.text
        assert response.json()["preview_hash"] == old_hash
    assert len({response.json()["batch_id"] for response in responses}) == 4
    rows = [_batch(db_session, response.json()["batch_id"]) for response in responses]
    assert [row.source_file_name for row in rows] == ["first.csv", "renamed.CSV", None, None]
    assert [row.source_file_sha256 for row in rows] == [
        hashlib.sha256(data).hexdigest(), hashlib.sha256(data).hexdigest(),
        hashlib.sha256(other_bytes).hexdigest(), None,
    ]
    assert rows[0].source_file_sha256 != rows[2].source_file_sha256


@pytest.mark.parametrize("kind", ["schedule", "grades"])
@pytest.mark.parametrize("scope", ["partial", "full"])
def test_c5_import_preview_commit_and_committed_supersession_project_exact_source_ref(
    client, source_actor, db_session, kind, scope
):
    user, headers = source_actor
    record = _schedule_record() if kind == "schedule" else _grade_record()
    data = json.dumps([record], ensure_ascii=False, indent=2).encode("utf-8")
    meta = _meta(kind=kind, source_format="json", scope=scope)
    preview = _multipart_preview(client, headers, data, filename="facts.JSON", meta=meta)
    assert preview.status_code == 200, preview.text
    batch = preview.json()
    expected = {
        "source_kind": "academic_batch",
        "source_id": batch["batch_id"],
        "label": f"学业导入·{kind}·{TERM}",
        "scope": "personal",
        "publisher": None,
        "source_url": None,
        "file_name": "facts.JSON",
        "file_sha256": hashlib.sha256(data).hexdigest(),
        "captured_at": "2026-11-20T01:00:00Z",
        "effective_at": None,
        "expires_at": None,
        "usable": False,
        "availability_status": "blocked_by_source",
        "block_reason": "source_not_effective",
    }
    assert _source(client, headers, batch["batch_id"]) == expected
    committed = _commit(client, headers, batch, key=f"b10-source-{kind}-{scope}-first")
    assert committed["revision"] == 1
    expected.update(usable=True, availability_status="usable", block_reason=None)
    assert _source(client, headers, batch["batch_id"]) == expected
    stored = _batch(db_session, batch["batch_id"])
    assert (stored.status, stored.result_revision, stored.scope) == ("committed", 1, scope)
    assert (stored.source_file_sha256, stored.source_file_name) == (
        hashlib.sha256(data).hexdigest(), "facts.JSON",
    )
    model = CourseMeeting if kind == "schedule" else GradeAttempt
    facts = db_session.scalars(sa.select(model).where(model.user_id == user.id)).all()
    assert len(facts) == 1
    assert facts[0].source_batch_id == batch["batch_id"]

    replacement = _multipart_preview(client, headers, data, filename="replacement.json", meta=meta)
    assert replacement.status_code == 200, replacement.text
    replacement_batch = replacement.json()
    result = _commit(
        client, headers, replacement_batch, key=f"b10-source-{kind}-{scope}-replacement"
    )
    assert result["revision"] == 2
    superseded = _batch(db_session, batch["batch_id"])
    assert (superseded.status, superseded.result_revision) == ("superseded", 1)
    assert _source(client, headers, batch["batch_id"]) == expected
    current_source = _source(client, headers, replacement_batch["batch_id"])
    assert current_source == {
        **expected, "source_id": replacement_batch["batch_id"], "file_name": "replacement.json",
    }


def test_c9_export_has_exact_keys_orders_created_at_then_id_and_contains_only_self(
    client, source_actor, db_session
):
    user, headers = source_actor
    data = _schedule_csv()
    first = _multipart_preview(client, headers, data, filename="first.csv")
    second = _multipart_preview(client, headers, data, filename="second.csv")
    third = _json_preview(client, headers)
    for response in (first, second, third):
        assert response.status_code == 200, response.text
    own_ids = [response.json()["batch_id"] for response in (first, second, third)]
    created_at = datetime(2026, 11, 20, 1, 0)
    for batch_id, timestamp in zip(own_ids, [created_at + timedelta(hours=1), created_at, created_at]):
        db_session.execute(
            sa.update(AcademicImportBatch).where(AcademicImportBatch.id == batch_id)
            .values(created_at=timestamp)
        )
    db_session.commit()

    other = _make_user(db_session, "b10_source_other")
    other_headers = _login(client, other.username)
    foreign = _json_preview(client, other_headers, kind="grades")
    assert foreign.status_code == 200, foreign.text
    foreign_id = foreign.json()["batch_id"]
    headers = _login(client, user.username)
    response = client.get(f"{API}/privacy/export", headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) == EXPORT_KEYS
    assert len(payload) == 14
    assert "academic_import_records" not in payload
    rows = payload["academic_import_batches"]
    assert len(rows) == 3
    assert all(set(row) == BATCH_EXPORT_KEYS for row in rows)
    assert all(len(row) == 10 for row in rows)
    assert [row["id"] for row in rows] == [own_ids[1], own_ids[2], own_ids[0]]
    assert foreign_id not in {row["id"] for row in rows}
    assert rows == sorted(rows, key=lambda row: (row["created_at"], row["id"]))
    for row in rows:
        position = own_ids.index(row["id"])
        assert row == {
            "id": own_ids[position], "kind": "schedule", "term": TERM, "scope": "partial",
            "source_profile": "p1_template", "source_format": "json" if position == 2 else "csv",
            "source_file_sha256": None if position == 2 else hashlib.sha256(data).hexdigest(),
            "source_file_name": ["first.csv", "second.csv", None][position],
            "status": "previewed",
            "created_at": "2026-11-20T02:00:00Z" if position == 0 else "2026-11-20T01:00:00Z",
        }


def test_c10_privacy_delete_keeps_removed_keys_and_five_step_order_and_removes_facts(
    client, source_actor, db_session
):
    from app.core.db import engine

    user, headers = source_actor
    batch_ids = []
    for kind in ("schedule", "grades"):
        record = _schedule_record() if kind == "schedule" else _grade_record()
        data = json.dumps([record], ensure_ascii=False).encode("utf-8")
        response = _multipart_preview(
            client, headers, data, filename=f"{kind}.json",
            meta=_meta(kind=kind, source_format="json"),
        )
        assert response.status_code == 200, response.text
        batch = response.json()
        batch_ids.append(batch["batch_id"])
        _commit(client, headers, batch, key=f"b10-source-cleanup-{kind}")
    assert db_session.scalar(sa.select(sa.func.count()).select_from(GradeAttempt)) == 1
    assert db_session.scalar(sa.select(sa.func.count()).select_from(CourseMeeting)) == 1
    db_session.rollback()
    deletion_order = []

    def record_delete(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("DELETE FROM "):
            deletion_order.append(statement.lstrip().split()[2].strip('"[]`').lower())

    sa.event.listen(engine, "before_cursor_execute", record_delete)
    try:
        response = client.post(
            f"{API}/privacy/delete-request", headers=headers,
            json={"confirm": True, "scopes": ["personal_documents", "conversations", "study", "academics"]},
        )
    finally:
        sa.event.remove(engine, "before_cursor_execute", record_delete)
    assert response.status_code == 200, response.text
    assert response.json()["removed"] == {
        "personal_documents": 0, "conversations": 0, "study": 0,
        "course_meetings": 1, "grade_attempts": 1,
        "academic_import_records": 2, "academic_import_batches": 2,
    }
    assert deletion_order == [
        "citation_click_log",
        "personal_wiki_source",
        "course_meeting", "grade_attempt", "academic_import_record",
        "academic_import_batch", "mutation_record",
    ]
    db_session.expire_all()
    for model in (CourseMeeting, GradeAttempt, AcademicImportBatch, MutationRecord):
        assert db_session.scalar(
            sa.select(sa.func.count()).select_from(model).where(model.user_id == user.id)
        ) == 0
    assert db_session.scalar(sa.select(sa.func.count()).select_from(AcademicImportRecord)) == 0
    for batch_id in batch_ids:
        source = client.get(f"{API}/sources/academic_batch/{batch_id}", headers=headers)
        assert source.status_code == 404, source.text
        assert source.json()["code"] == "NOT_FOUND"
