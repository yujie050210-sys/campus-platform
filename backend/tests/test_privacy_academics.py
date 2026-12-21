"""B08-B2 冻结验收：隐私清理扩展到学业五表。

全部数据只写 conftest 的进程私有临时库与临时文件根；不读真实 .env/业务库/
uploads/学校材料，不连学校服务，不调用真实外部模型。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as SASession

from app.auth.service import hash_password
from app.core.clock import clock
from app.core.db import SessionLocal
from app.db.models import (
    AcademicImportAudit,
    AcademicImportBatch,
    AcademicImportRecord,
    AuditLog,
    CourseMeeting,
    GradeAttempt,
    MutationRecord,
    StudyTask,
    User,
)

API = "/api/v1"
BROWSER = "http://127.0.0.1:8000"
PASSWORD = "b08-b2-privacy-password-2026"
T1 = "2026-2027-1"
T2 = "2026-2027-2"
COMMIT_ACTION = "academic.import.commit"
ALL_SCOPES = ["academics", "conversations", "personal_documents", "study"]

SNAPSHOT_TABLES = (
    "course_meeting",
    "grade_attempt",
    "academic_import_batch",
    "academic_import_record",
    "academic_import_audit",
    "mutation_record",
    "audit_log",
)

GRADE_KEYS = {
    "id",
    "term",
    "course_name",
    "course_kind",
    "credit",
    "score_raw",
    "score_numeric",
    "gpa",
    "attempt_key",
    "created_at",
    "updated_at",
}
COURSE_KEYS = {
    "id",
    "term",
    "course_name",
    "teacher",
    "location",
    "campus",
    "weekday",
    "section_start",
    "section_end",
    "weeks_csv",
    "created_at",
    "updated_at",
}

_MISSING = object()


# ---------------------------------------------------------------------------
# 账号 / HTTP / 快照
# ---------------------------------------------------------------------------
def _make_user(db, username: str) -> User:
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


def _login(client, username: str) -> dict[str, str]:
    from tests.owner_support import login_headers
    return login_headers(client, username)


def _delete_request(
    client,
    headers: dict[str, str],
    *,
    scopes=_MISSING,
    password: str = PASSWORD,
    confirm: bool = True,
):
    body = {"confirm": confirm, "scopes": ["academics", "conversations", "personal_documents", "study"]}
    if password != PASSWORD:
        body["password"] = password
    if scopes is not _MISSING:
        body["scopes"] = scopes
    response = client.post(f"{API}/privacy/delete-request", json=body, headers=headers)
    if response.status_code == 200:
        headers['X-Workspace-Generation'] = str(response.json()['generation'])
        client.headers['X-Workspace-Generation'] = str(response.json()['generation'])
    return response


def _snapshot(db_path: Path) -> dict[str, list[tuple]]:
    with closing(sqlite3.connect(str(db_path))) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        return {
            table: [tuple(row) for row in raw.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]
            for table in SNAPSHOT_TABLES
        }


def _table_rows(db_path: Path, table: str) -> list[tuple]:
    with closing(sqlite3.connect(str(db_path))) as raw:
        return [tuple(row) for row in raw.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]


def _install_privacy_audit_insert_failure(db_path: Path) -> None:
    """让真实 audit_log INSERT 在 SQLite 层失败，而不是 monkeypatch audit 函数。"""
    with closing(sqlite3.connect(str(db_path))) as raw:
        raw.execute(
            """
            CREATE TRIGGER fail_privacy_delete_audit_insert
            BEFORE INSERT ON audit_log
            WHEN NEW.action = 'privacy.delete'
            BEGIN
                SELECT RAISE(ABORT, 'injected-audit-insert-failure');
            END
            """
        )
        raw.commit()


def _privacy_audit_details(user_id: int) -> list[dict]:
    db = SessionLocal()
    try:
        rows = db.scalars(
            select(AuditLog)
            .where(AuditLog.action == "privacy.delete", AuditLog.actor_id == user_id)
            .order_by(AuditLog.id)
        ).all()
        return [json.loads(row.detail_json) for row in rows]
    finally:
        db.close()


def _mutation_rows(user_id: int) -> dict[tuple[str, str], str]:
    db = SessionLocal()
    try:
        rows = db.scalars(select(MutationRecord).where(MutationRecord.user_id == user_id)).all()
        return {(row.action, row.key): row.status for row in rows}
    finally:
        db.close()


def _user_academic_state(db_path: Path, user_id: int) -> dict:
    with closing(sqlite3.connect(str(db_path))) as raw:
        batch_ids = [
            row[0]
            for row in raw.execute(
                "SELECT id FROM academic_import_batch WHERE user_id=? ORDER BY id", (user_id,)
            )
        ]
        if batch_ids:
            placeholders = ",".join("?" for _ in batch_ids)
            records = [
                tuple(row)
                for row in raw.execute(
                    f"SELECT * FROM academic_import_record WHERE batch_id IN ({placeholders}) ORDER BY id",
                    batch_ids,
                )
            ]
        else:
            records = []
        return {
            "course_meeting": [
                tuple(row)
                for row in raw.execute(
                    "SELECT * FROM course_meeting WHERE user_id=? ORDER BY id", (user_id,)
                )
            ],
            "grade_attempt": [
                tuple(row)
                for row in raw.execute(
                    "SELECT * FROM grade_attempt WHERE user_id=? ORDER BY id", (user_id,)
                )
            ],
            "academic_import_batch": [
                tuple(row)
                for row in raw.execute(
                    "SELECT * FROM academic_import_batch WHERE user_id=? ORDER BY id", (user_id,)
                )
            ],
            "academic_import_record": records,
            "academic_import_audit": [
                tuple(row)
                for row in raw.execute(
                    "SELECT * FROM academic_import_audit WHERE user_id=? ORDER BY id", (user_id,)
                )
            ],
            "mutation_record": [
                tuple(row)
                for row in raw.execute(
                    "SELECT * FROM mutation_record WHERE user_id=? ORDER BY action, key", (user_id,)
                )
            ],
        }


# ---------------------------------------------------------------------------
# 合成学业数据
# ---------------------------------------------------------------------------
def _now_naive() -> datetime:
    return clock.now().replace(tzinfo=None)


def _seed_academic_state(db, user_id: int, marker: str) -> dict:
    now = _now_naive()
    future = now + timedelta(hours=1)
    past = now - timedelta(hours=1)
    specs = [
        ("schedule", T1, "previewed", None, future),
        ("schedule", T2, "committed", 1, future),
        ("grades", T1, "expired", None, past),
        ("grades", T2, "superseded", None, future),
    ]
    batches = []
    for index, (kind, term, status, result_revision, expires_at) in enumerate(specs):
        batch = AcademicImportBatch(
            user_id=user_id,
            kind=kind,
            source_profile="p1_template",
            source_format="json",
            term=term,
            scope="partial",
            status=status,
            preview_hash=hashlib.sha256(f"{marker}-{index}".encode()).hexdigest(),
            adapter_version="p1-v1",
            base_revision=0,
            result_revision=result_revision,
            identity_status="user_attested",
            created_at=now,
            expires_at=expires_at,
        )
        db.add(batch)
        db.flush()
        db.add(
            AcademicImportRecord(
                batch_id=batch.id,
                payload_json=json.dumps(
                    {"marker": marker, "index": index}, ensure_ascii=False, sort_keys=True
                ),
                row_ref=f"row-{index}",
                record_key=f"key-{index}",
            )
        )
        db.add(
            AcademicImportAudit(
                user_id=user_id,
                batch_id=batch.id,
                action="preview",
                reason_code=None,
                record_count=1,
                created_at=now,
            )
        )
        batches.append(batch)

    db.add(
        CourseMeeting(
            user_id=user_id,
            term=T1,
            course_name=f"{marker}-课程",
            teacher="合成教师",
            location="A101",
            weekday=1,
            section_start=1,
            section_end=2,
            weeks_csv="1,2",
            source_batch_id=batches[0].id,
            created_at=now,
            updated_at=now,
        )
    )
    db.add(
        GradeAttempt(
            user_id=user_id,
            term=T1,
            course_name=f"{marker}-成绩",
            course_kind="必修",
            credit=2,
            score_raw="90",
            score_numeric=90,
            gpa=4,
            attempt_key="default",
            source_batch_id=batches[2].id,
            created_at=now,
            updated_at=now,
        )
    )
    db.add(
        MutationRecord(
            user_id=user_id,
            action=COMMIT_ACTION,
            key=f"{marker}-commit",
            request_hash="a" * 64,
            result_json="{}",
            created_at=now,
            status="active",
            expires_at=None,
            resource_refs_json="[]",
        )
    )
    db.add(
        MutationRecord(
            user_id=user_id,
            action="task.create",
            key=f"{marker}-task",
            request_hash="b" * 64,
            result_json="{}",
            created_at=now,
            status="active",
            expires_at=None,
            resource_refs_json="[]",
        )
    )
    db.commit()
    return {"batches": batches, "now": now}


def _schedule_record(term: str = T1, **overrides) -> dict:
    record = {
        "course_name": "合成课表课程",
        "teacher": "合成教师",
        "location": "A101",
        "weekday": 1,
        "section_start": 1,
        "section_end": 2,
        "weeks": [1, 2, 3],
        "term": term,
    }
    record.update(overrides)
    return record


def _grade_record(term: str = T1, **overrides) -> dict:
    record = {
        "course_name": "合成成绩课程",
        "course_kind": "必修",
        "credit": "2",
        "score_raw": "90",
        "gpa": "4.0",
        "attempt_key": "default",
        "term": term,
    }
    record.update(overrides)
    return record


# ---------------------------------------------------------------------------
# B1 导入 HTTP 工具
# ---------------------------------------------------------------------------
def _preview(client, headers, *, kind: str, term: str, records: list[dict]):
    return client.post(
        f"{API}/academics/imports",
        json={
            "kind": kind,
            "term": term,
            "source_profile": "p1_template",
            "source_format": "json",
            "scope": "partial",
            "records": records,
            "raw_text": None,
        },
        headers=headers,
    )


def _commit_body(batch: dict, key: str) -> dict:
    return {
        "expected_revision": batch["base_revision"],
        "preview_hash": batch["preview_hash"],
        "idempotency_key": key,
        "explicit_confirmation": True,
        "scope": batch["scope"],
    }


def _commit(client, headers, batch_id: int, body: dict):
    return client.post(
        f"{API}/academics/imports/{batch_id}/commit", json=body, headers=headers
    )


def _seed_committed_schedule(client, headers, *, marker: str, term: str = T1) -> tuple[dict, dict]:
    preview = _preview(
        client,
        headers,
        kind="schedule",
        term=term,
        records=[_schedule_record(term=term, course_name=marker, weeks=[1, 2])],
    )
    assert preview.status_code == 200, preview.text
    batch = preview.json()
    body = _commit_body(batch, key=f"{marker}-commit")
    committed = _commit(client, headers, batch["batch_id"], body)
    assert committed.status_code == 200, committed.text
    return batch, body


# ---------------------------------------------------------------------------
# c1：五类 scopes 输入
# ---------------------------------------------------------------------------
def test_c1_default_scopes_include_academics_and_clean_all(
    client, db_session, b01_db_path: Path
) -> None:
    user = _make_user(db_session, "b08-b2-c1-default")
    _seed_academic_state(db_session, user.id, "C1DEFAULT")
    headers = _login(client, user.username)

    response = _delete_request(client, headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["scopes"] == ALL_SCOPES
    assert payload["removed"] == {
        "personal_documents": 0,
        "conversations": 0,
        "study": 0,
        "course_meetings": 1,
        "grade_attempts": 1,
        "academic_import_batches": 4,
        "academic_import_records": 4,
    }

    details = _privacy_audit_details(user.id)
    assert details == [
        {
            "scopes": ALL_SCOPES,
            "removed": {
                "personal_documents": 0,
                "conversations": 0,
                "study": 0,
                "course_meetings": 1,
                "grade_attempts": 1,
                "academic_import_batches": 4,
                "academic_import_records": 4,
            },
            "failed_files": 0,
            "academic_commit_mutations_deleted": 1,
        }
    ]
    after = _snapshot(b01_db_path)
    assert after["course_meeting"] == []
    assert after["grade_attempt"] == []
    assert after["academic_import_batch"] == []
    assert after["academic_import_record"] == []
    assert len(after["academic_import_audit"]) == 4
    assert _mutation_rows(user.id) == {("task.create", "C1DEFAULT-task"): "invalidated"}


@pytest.mark.parametrize(
    "case,scopes",
    [
        ("null", None),
        ("empty", []),
        ("pure-illegal", ["bogus"]),
        ("mixed-illegal", ["study", "bogus"]),
    ],
    ids=["null", "empty", "pure-illegal", "mixed-illegal"],
)
def test_c1_invalid_scopes_are_422_with_zero_change(
    client, db_session, b01_db_path: Path, case: str, scopes
) -> None:
    user = _make_user(db_session, f"b08-b2-c1-{case}")
    _seed_academic_state(db_session, user.id, f"C1{case}")
    headers = _login(client, user.username)
    before = _snapshot(b01_db_path)

    response = _delete_request(client, headers, scopes=scopes)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert _snapshot(b01_db_path) == before
    assert _privacy_audit_details(user.id) == []


# ---------------------------------------------------------------------------
# c2：五步删除、计数、审计保留
# ---------------------------------------------------------------------------
def test_c2_five_steps_count_and_academic_audit_is_preserved(
    client, db_session, b01_db_path: Path
) -> None:
    user = _make_user(db_session, "b08-b2-c2")
    _seed_academic_state(db_session, user.id, "C2")
    headers = _login(client, user.username)
    audit_before = _table_rows(b01_db_path, "academic_import_audit")
    assert len(audit_before) == 4
    assert {row[2] for row in audit_before} == {1, 2, 3, 4}

    response = _delete_request(client, headers, scopes=["academics"])
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["scopes"] == ["academics"]
    assert payload["removed"] == {
        "course_meetings": 1,
        "grade_attempts": 1,
        "academic_import_records": 4,
        "academic_import_batches": 4,
    }
    assert payload["failed_files"] == 0

    details = _privacy_audit_details(user.id)
    assert details == [
        {
            "scopes": ["academics"],
            "removed": {
                "course_meetings": 1,
                "grade_attempts": 1,
                "academic_import_records": 4,
                "academic_import_batches": 4,
            },
            "failed_files": 0,
            "academic_commit_mutations_deleted": 1,
        }
    ]
    assert "academics_breakdown" not in details[0]

    after = _snapshot(b01_db_path)
    assert after["course_meeting"] == []
    assert after["grade_attempt"] == []
    assert after["academic_import_batch"] == []
    assert after["academic_import_record"] == []
    assert len(after["academic_import_audit"]) == len(audit_before)
    for old, new in zip(audit_before, after["academic_import_audit"]):
        assert new[0] == old[0]  # id
        assert new[1] == old[1]  # user_id
        assert new[2] is None  # 被删批次的 batch_id 变 NULL
        assert new[3:] == old[3:]  # action/reason/record_count/created_at 保留
    assert _mutation_rows(user.id) == {("task.create", "C2-task"): "invalidated"}


def test_c2_user_without_academic_data_still_gets_zero_keys(
    client, db_session
) -> None:
    user = _make_user(db_session, "b08-b2-c2-empty")
    headers = _login(client, user.username)

    response = _delete_request(client, headers, scopes=["academics"])
    assert response.status_code == 200, response.text
    assert response.json()["removed"] == {
        "course_meetings": 0,
        "grade_attempts": 0,
        "academic_import_records": 0,
        "academic_import_batches": 0,
    }
    details = _privacy_audit_details(user.id)
    assert details[0]["academic_commit_mutations_deleted"] == 0


# ---------------------------------------------------------------------------
# c3：删除后的三分支
# ---------------------------------------------------------------------------
def test_c3_branch1_old_batch_id_is_404_after_delete(
    client, db_session, b01_db_path: Path
) -> None:
    user = _make_user(db_session, "b08-b2-c3-branch1")
    headers = _login(client, user.username)
    old_batch, old_body = _seed_committed_schedule(client, headers, marker="分支一")
    old_id = old_batch["batch_id"]

    deleted = _delete_request(client, headers, scopes=["academics"])
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["removed"]["academic_import_batches"] == 1
    assert _snapshot(b01_db_path)["course_meeting"] == []

    stale = _commit(client, headers, old_id, old_body)
    assert stale.status_code == 404, stale.text
    assert stale.json()["code"] == "BATCH_NOT_FOUND"
    assert _snapshot(b01_db_path)["course_meeting"] == []
    assert _snapshot(b01_db_path)["mutation_record"] == []


def test_c3_branch2_reused_id_with_different_hash_is_preview_hash_mismatch(
    client, db_session, b01_db_path: Path
) -> None:
    user = _make_user(db_session, "b08-b2-c3-branch2")
    headers = _login(client, user.username)
    old_batch, old_body = _seed_committed_schedule(client, headers, marker="分支二旧")
    old_id = old_batch["batch_id"]

    deleted = _delete_request(client, headers, scopes=["academics"])
    assert deleted.status_code == 200, deleted.text

    new_preview = _preview(
        client,
        headers,
        kind="schedule",
        term=T1,
        records=[_schedule_record(term=T1, course_name="分支二新", weeks=[3])],
    )
    assert new_preview.status_code == 200, new_preview.text
    new_batch = new_preview.json()
    assert new_batch["batch_id"] == old_id  # 普通 INTEGER PK，空表后 id 复用
    assert new_batch["preview_hash"] != old_batch["preview_hash"]
    assert new_batch["base_revision"] == 0
    before_facts = _snapshot(b01_db_path)

    stale = _commit(client, headers, old_id, old_body)
    assert stale.status_code == 409, stale.text
    assert stale.json()["code"] == "PREVIEW_HASH_MISMATCH"
    after_facts = _snapshot(b01_db_path)
    assert after_facts["course_meeting"] == before_facts["course_meeting"] == []
    assert after_facts["grade_attempt"] == before_facts["grade_attempt"] == []
    batch = db_session.get(AcademicImportBatch, old_id)
    db_session.refresh(batch)
    assert batch is not None and batch.status == "previewed" and batch.result_revision is None


def test_c3_branch2_expired_new_preview_wins_with_batch_expired(
    client, db_session, b01_db_path: Path
) -> None:
    user = _make_user(db_session, "b08-b2-c3-expired")
    headers = _login(client, user.username)
    old_batch, old_body = _seed_committed_schedule(client, headers, marker="过期旧")
    old_id = old_batch["batch_id"]

    deleted = _delete_request(client, headers, scopes=["academics"])
    assert deleted.status_code == 200, deleted.text
    new_preview = _preview(
        client,
        headers,
        kind="schedule",
        term=T1,
        records=[_schedule_record(term=T1, course_name="过期新", weeks=[4])],
    )
    assert new_preview.status_code == 200, new_preview.text
    assert new_preview.json()["batch_id"] == old_id

    db = SessionLocal()
    try:
        db.execute(
            update(AcademicImportBatch)
            .where(AcademicImportBatch.id == old_id)
            .values(expires_at=_now_naive() - timedelta(seconds=1))
        )
        db.commit()
    finally:
        db.close()

    stale = _commit(client, headers, old_id, old_body)
    assert stale.status_code == 409, stale.text
    assert stale.json()["code"] == "BATCH_EXPIRED"
    assert _snapshot(b01_db_path)["course_meeting"] == []


def test_c3_branch3_recreated_identical_content_reuses_id_and_hash(
    client, db_session, b01_db_path: Path
) -> None:
    """分支 3：受控残余边界，记录实际结果；同时对 c8 的修订号复位作回归。"""
    user = _make_user(db_session, "b08-b2-c3-branch3")
    headers = _login(client, user.username)
    old_batch, old_body = _seed_committed_schedule(client, headers, marker="分支三")
    old_id = old_batch["batch_id"]

    deleted = _delete_request(client, headers, scopes=["academics"])
    assert deleted.status_code == 200, deleted.text
    new_preview = _preview(
        client,
        headers,
        kind="schedule",
        term=T1,
        records=[_schedule_record(term=T1, course_name="分支三", weeks=[1, 2])],
    )
    assert new_preview.status_code == 200, new_preview.text
    new_batch = new_preview.json()
    assert new_batch["batch_id"] == old_id
    assert new_batch["preview_hash"] == old_batch["preview_hash"]
    assert new_batch["base_revision"] == 0

    accepted = _commit(client, headers, old_id, old_body)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["committed"] is True
    assert accepted.json()["revision"] == 1
    assert _snapshot(b01_db_path)["course_meeting"]
    batch = db_session.get(AcademicImportBatch, old_id)
    db_session.refresh(batch)
    assert batch is not None
    assert batch.status == "committed"
    assert batch.result_revision == 1


# ---------------------------------------------------------------------------
# c5：导出契约
# ---------------------------------------------------------------------------
def _tokens(text: str):
    return json.loads(
        text,
        parse_int=lambda raw: ("number", raw),
        parse_float=lambda raw: ("number", raw),
    )


def _all_keys(value) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        keys.update(value)
        for child in value.values():
            keys.update(_all_keys(child))
    elif isinstance(value, list):
        for child in value:
            keys.update(_all_keys(child))
    return keys


def _seed_export_data(client, headers) -> list[dict]:
    t1_preview = _preview(
        client,
        headers,
        kind="grades",
        term=T1,
        records=[
            _grade_record(course_name="csrf_token", credit=2, score_raw="90", gpa=4, attempt_key="a1"),
            _grade_record(course_name="成绩小数", credit=2.5, score_raw="89.5", gpa=4.25, attempt_key="a2"),
            _grade_record(course_name="成绩零", credit=0, score_raw="0", gpa=0, attempt_key="a3"),
        ],
    )
    assert t1_preview.status_code == 200, t1_preview.text
    batch = t1_preview.json()
    committed = _commit(client, headers, batch["batch_id"], _commit_body(batch, "c5-grades-1"))
    assert committed.status_code == 200, committed.text

    t2_preview = _preview(
        client,
        headers,
        kind="grades",
        term=T2,
        records=[
            _grade_record(term=T2, course_name="成绩上界", credit=30, score_raw="100", gpa=5, attempt_key="a4"),
            _grade_record(
                term=T2,
                course_name="成绩缺省",
                credit=None,
                score_raw="优秀",
                gpa=None,
                attempt_key="a5",
            ),
            _grade_record(
                term=T2,
                course_name="成绩原文",
                credit="2",
                score_raw="  +92.5  ",
                gpa="3.5",
                attempt_key="a6",
            ),
        ],
    )
    assert t2_preview.status_code == 200, t2_preview.text
    batch = t2_preview.json()
    committed = _commit(client, headers, batch["batch_id"], _commit_body(batch, "c5-grades-2"))
    assert committed.status_code == 200, committed.text

    schedule_t1 = _preview(
        client,
        headers,
        kind="schedule",
        term=T1,
        records=[_schedule_record(term=T1, course_name="csrf_token", weeks=[1])],
    )
    assert schedule_t1.status_code == 200, schedule_t1.text
    batch = schedule_t1.json()
    assert _commit(client, headers, batch["batch_id"], _commit_body(batch, "c5-course-1")).status_code == 200
    schedule_t2 = _preview(
        client,
        headers,
        kind="schedule",
        term=T2,
        records=[_schedule_record(term=T2, course_name="第二学期课程", weekday=2, weeks=[2])],
    )
    assert schedule_t2.status_code == 200, schedule_t2.text
    batch = schedule_t2.json()
    assert _commit(client, headers, batch["batch_id"], _commit_body(batch, "c5-course-2")).status_code == 200

    return _tokens(t1_preview.text)["records"] + _tokens(t2_preview.text)["records"]


def test_c5_export_has_both_tables_whitelist_keys_and_sorted(
    client, db_session, b01_db_path: Path
) -> None:
    user = _make_user(db_session, "b08-b2-c5")
    headers = _login(client, user.username)
    preview_rows = _seed_export_data(client, headers)

    response = client.get(f"{API}/privacy/export", headers=headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) == {
        "exported_at",
        "profile",
        "plans",
        "tasks",
        "focus_sessions",
        "checkins",
        "personal_documents",
        "conversations",
        "messages",
        "course_meetings",
        "grade_attempts",
        "academic_import_batches", "track_targets",
        "personal_wiki_pages",
    }
    assert len(payload["grade_attempts"]) == 6
    assert len(payload["course_meetings"]) == 2
    assert all(set(row) == GRADE_KEYS for row in payload["grade_attempts"])
    assert all(set(row) == COURSE_KEYS for row in payload["course_meetings"])
    assert payload["grade_attempts"] == sorted(
        payload["grade_attempts"], key=lambda row: (row["term"], row["id"])
    )
    assert payload["course_meetings"] == sorted(
        payload["course_meetings"], key=lambda row: (row["term"], row["id"])
    )
    assert all(row["updated_at"] is not None for row in payload["grade_attempts"])
    assert all(row["created_at"] is not None for row in payload["course_meetings"])

    # 合法正文（课程名/成绩原文）不是凭据字段，必须能导出且不 500。
    grade_by_name = {row["course_name"]: row for row in payload["grade_attempts"]}
    course_by_name = {row["course_name"]: row for row in payload["course_meetings"]}
    assert grade_by_name["csrf_token"]["score_raw"] == "90"
    assert course_by_name["csrf_token"]["course_name"] == "csrf_token"
    assert grade_by_name["成绩原文"]["score_raw"] == "  +92.5  "

    # 数值按真实 HTTP JSON number token 比较，不经 ORM Decimal 字符串。
    export_tokens = _tokens(response.text)["grade_attempts"]
    for pr in preview_rows:
        key = tuple(pr[field] for field in ("term", "course_name", "attempt_key"))
        er = next(
            row
            for row in export_tokens
            if tuple(row[field] for field in ("term", "course_name", "attempt_key")) == key
        )
        for field in ("credit", "score_numeric", "gpa"):
            assert er[field] == pr[field], (key, field)

    token_by_name = {row["course_name"]: row for row in export_tokens}
    assert token_by_name["csrf_token"]["credit"] == ("number", "2.0")
    assert token_by_name["csrf_token"]["score_numeric"] == ("number", "90.0")
    assert token_by_name["csrf_token"]["gpa"] == ("number", "4.0")
    assert token_by_name["成绩零"]["credit"] == ("number", "0.0")
    assert token_by_name["成绩上界"]["credit"] == ("number", "30.0")
    assert token_by_name["成绩上界"]["score_numeric"] == ("number", "100.0")
    assert token_by_name["成绩上界"]["gpa"] == ("number", "5.0")
    assert token_by_name["成绩缺省"]["credit"] is None
    assert token_by_name["成绩缺省"]["score_numeric"] is None
    assert token_by_name["成绩缺省"]["gpa"] is None
    assert token_by_name["成绩原文"]["score_numeric"] == ("number", "92.5")

    forbidden = {
        "academic_import_batch",
        "academic_import_record",
        "academic_import_audit",
        "batch_id",
        "preview_hash",
        "payload_json",
        "record_key",
        "row_ref",
        "source_batch_id",
        "identity_status",
        "user_id",
    }
    assert not (_all_keys(payload) & forbidden)
    assert "academic_import_batches" in payload
    assert "academic_import_records" not in payload


def test_c5_negative_zero_tokens_roundtrip(client, db_session) -> None:
    """R1：负零在 preview 与入库后的 export 必须是同一正零 number token。"""
    user = _make_user(db_session, "b08-b2-c5-negative-zero")
    headers = _login(client, user.username)
    preview = _preview(
        client,
        headers,
        kind="grades",
        term=T1,
        records=[
            _grade_record(
                course_name="负零成绩",
                credit="-0.00",
                score_raw="-0",
                gpa="-0.00",
                attempt_key="negative-zero",
            ),
            _grade_record(
                course_name="负零成绩两位",
                credit="-0.00",
                score_raw="-0.00",
                gpa="-0.00",
                attempt_key="negative-zero-2",
            ),
        ],
    )
    assert preview.status_code == 200, preview.text
    batch = preview.json()
    preview_rows = {
        row["attempt_key"]: row for row in _tokens(preview.text)["records"]
    }
    expected = {"negative-zero": "-0", "negative-zero-2": "-0.00"}
    for attempt_key, raw_score in expected.items():
        preview_row = preview_rows[attempt_key]
        assert preview_row["score_raw"] == raw_score
        for field in ("credit", "score_numeric", "gpa"):
            assert preview_row[field] == ("number", "0.0"), (attempt_key, field)

    committed = _commit(
        client, headers, batch["batch_id"], _commit_body(batch, "c5-negative-zero")
    )
    assert committed.status_code == 200, committed.text

    response = client.get(f"{API}/privacy/export", headers=headers)
    assert response.status_code == 200, response.text
    export_rows = {
        row["attempt_key"]: row for row in _tokens(response.text)["grade_attempts"]
    }
    for attempt_key, raw_score in expected.items():
        preview_row = preview_rows[attempt_key]
        export_row = export_rows[attempt_key]
        assert export_row["score_raw"] == raw_score
        for field in ("credit", "score_numeric", "gpa"):
            assert preview_row[field] == export_row[field] == ("number", "0.0"), (
                attempt_key,
                field,
            )


# ---------------------------------------------------------------------------
# c6：双用户隔离
# ---------------------------------------------------------------------------
def test_c6_delete_and_export_do_not_touch_other_user(
    client, db_session, b01_db_path: Path
) -> None:
    user_a = _make_user(db_session, "b08-b2-c6-a")
    user_b = _make_user(db_session, "b08-b2-c6-b")
    _seed_academic_state(db_session, user_a.id, "C6A")
    _seed_academic_state(db_session, user_b.id, "C6B")
    headers_a = _login(client, user_a.username)

    before_b = _user_academic_state(b01_db_path, user_b.id)
    assert len(before_b["academic_import_batch"]) == 4
    assert len(before_b["academic_import_record"]) == 4

    export_before = client.get(f"{API}/privacy/export", headers=headers_a)
    assert export_before.status_code == 200, export_before.text
    assert "C6A" in export_before.text
    assert "C6B" not in export_before.text

    deleted = _delete_request(client, headers_a, scopes=["academics"])
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["removed"]["course_meetings"] == 1
    assert deleted.json()["removed"]["academic_import_records"] == 4

    after_b = _user_academic_state(b01_db_path, user_b.id)
    assert after_b == before_b
    assert _user_academic_state(b01_db_path, user_a.id)["course_meeting"] == []
    assert _user_academic_state(b01_db_path, user_a.id)["academic_import_record"] == []

    export_a = client.get(f"{API}/privacy/export", headers=headers_a)
    assert export_a.status_code == 200, export_a.text
    assert "C6B" not in export_a.text
    assert [row["course_name"] for row in export_a.json()["course_meetings"]] == []
    assert [row["course_name"] for row in export_a.json()["grade_attempts"]] == []


# ---------------------------------------------------------------------------
# c7：事务切点与既有 B06 语义
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "step,needle",
    [
        ("course", "delete from course_meeting"),
        ("grade", "delete from grade_attempt"),
        ("record", "delete from academic_import_record"),
        ("batch", "delete from academic_import_batch"),
        ("mutation", "delete from mutation_record"),
    ],
    ids=["course", "grade", "record", "batch", "mutation"],
)
def test_c7_step_failure_rolls_back_everything(
    client, db_session, b01_db_path: Path, monkeypatch, step: str, needle: str
) -> None:
    user = _make_user(db_session, f"b08-b2-c7-step-{step}")
    _seed_academic_state(db_session, user.id, f"C7STEP{step.upper()}")
    headers = _login(client, user.username)
    before = _snapshot(b01_db_path)
    assert len(before["academic_import_batch"]) == 4
    assert len(before["academic_import_record"]) == 4
    assert len(before["mutation_record"]) == 2

    original = SASession.execute

    def _failing_execute(self, statement, *args, **kwargs):
        if needle in str(statement).lower():
            raise RuntimeError(f"injected-step-failure-{step}")
        return original(self, statement, *args, **kwargs)

    monkeypatch.setattr(SASession, "execute", _failing_execute)
    with pytest.raises(RuntimeError, match=f"injected-step-failure-{step}"):
        _delete_request(client, headers, scopes=["academics"])
    assert _snapshot(b01_db_path) == before
    assert _privacy_audit_details(user.id) == []


def test_c7_audit_insert_failure_rolls_back_everything(
    client, db_session, b01_db_path: Path
) -> None:
    user = _make_user(db_session, "b08-b2-c7-audit")
    _seed_academic_state(db_session, user.id, "C7AUDIT")
    headers = _login(client, user.username)
    _install_privacy_audit_insert_failure(b01_db_path)
    before = _snapshot(b01_db_path)

    with pytest.raises(IntegrityError, match="injected-audit-insert-failure"):
        _delete_request(client, headers, scopes=["academics"])
    assert _snapshot(b01_db_path) == before
    assert _privacy_audit_details(user.id) == []


def test_c7_final_commit_failure_rolls_back_everything(
    client, db_session, b01_db_path: Path, monkeypatch
) -> None:
    user = _make_user(db_session, "b08-b2-c7-commit")
    _seed_academic_state(db_session, user.id, "C7COMMIT")
    headers = _login(client, user.username)
    before = _snapshot(b01_db_path)

    def _failing_commit(self):
        raise RuntimeError("injected-final-commit-failure")

    monkeypatch.setattr(SASession, "commit", _failing_commit)
    with pytest.raises(RuntimeError, match="injected-final-commit-failure"):
        _delete_request(client, headers, scopes=["academics"])
    assert _snapshot(b01_db_path) == before


def test_c7_non_academics_scope_keeps_rows_and_invalidates_all_actions(
    client, db_session, b01_db_path: Path
) -> None:
    user = _make_user(db_session, "b08-b2-c7-scope")
    _seed_academic_state(db_session, user.id, "C7SCOPE")
    db_session.add(
        StudyTask(
            owner_id=user.id,
            title="待清理任务",
            scheduled_date=date(2026, 11, 18),
            estimated_minutes=25,
            priority="normal",
            status="todo",
            version=1,
        )
    )
    db_session.commit()
    headers = _login(client, user.username)
    academic_before = _user_academic_state(b01_db_path, user.id)

    response = _delete_request(client, headers, scopes=["study"])
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["scopes"] == ["study"]
    assert payload["removed"] == {"study": 1}
    assert "academic_import_batches" not in payload["removed"]

    academic_after = _user_academic_state(b01_db_path, user.id)
    assert academic_after["course_meeting"] == academic_before["course_meeting"]
    assert academic_after["grade_attempt"] == academic_before["grade_attempt"]
    assert academic_after["academic_import_batch"] == academic_before["academic_import_batch"]
    assert academic_after["academic_import_record"] == academic_before["academic_import_record"]
    assert academic_after["academic_import_audit"] == academic_before["academic_import_audit"]
    assert _mutation_rows(user.id) == {
        (COMMIT_ACTION, "C7SCOPE-commit"): "invalidated",
        ("task.create", "C7SCOPE-task"): "invalidated",
    }
    details = _privacy_audit_details(user.id)
    assert details == [
        {"scopes": ["study"], "removed": {"study": 1}, "failed_files": 0}
    ]
    assert "academic_commit_mutations_deleted" not in details[0]


@pytest.mark.parametrize(
    "case,body,code",
    [
        (
            "wrong-password",
            {"password": "not-the-password", "scopes": ["academics"], "confirm": True},
            "VALIDATION_ERROR",
        ),
        (
            "confirm-missing",
            {"scopes": ["academics"]},
            "VALIDATION_ERROR",
        ),
        (
            "confirm-false",
            {"scopes": ["academics"], "confirm": False},
            "VALIDATION_ERROR",
        ),
    ],
    ids=["wrong-password", "confirm-missing", "confirm-false"],
)
def test_c7_password_and_confirm_failures_change_nothing(
    client, db_session, b01_db_path: Path, case: str, body: dict, code: str
) -> None:
    if case == "confirm-missing":
        # 缺 confirm 必须是字段缺失，不能用 confirm:false 冒充。
        assert "confirm" not in body
    user = _make_user(db_session, f"b08-b2-c7-{case}")
    _seed_academic_state(db_session, user.id, f"C7{case}")
    headers = _login(client, user.username)
    before = _snapshot(b01_db_path)

    response = client.post(f"{API}/privacy/delete-request", json=body, headers=headers)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == code
    assert _snapshot(b01_db_path) == before
    assert _privacy_audit_details(user.id) == []
