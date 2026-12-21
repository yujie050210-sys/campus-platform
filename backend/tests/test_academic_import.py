"""B08-B1 学业导入 c6①–⑭ 业务验收。

全部使用合成 DTO 与合成文件；不读真实 .env/业务库，不写上传原件。
"""
from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.academics import schemas, service
from app.auth.service import hash_password
from app.core.db import SessionLocal, engine
from app.core.errors import AppError
from app.db.models import (
    AcademicImportAudit,
    AcademicImportBatch,
    AcademicImportRecord,
    CourseMeeting,
    GradeAttempt,
    MutationRecord,
    User,
)
from app.main import app

API = "/api/v1"
BROWSER = "http://127.0.0.1:8000"
PASSWORD = "b08-import-password-2026"
TERM = "2026-2027-1"
COMMIT_ACTION = "academic.import.commit"

MODELS = (
    AcademicImportBatch,
    AcademicImportRecord,
    AcademicImportAudit,
    CourseMeeting,
    GradeAttempt,
    MutationRecord,
)


# ---------------------------------------------------------------------------
# 账号 / 快照 / 请求工具
# ---------------------------------------------------------------------------
def _make_user(db, username: str = "b08_import") -> User:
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


def _login(client, username: str = "b08_import") -> dict[str, str]:
    from tests.owner_support import login_headers
    return login_headers(client, username)


def _counts(db) -> dict[str, int]:
    return {
        model.__tablename__: int(db.scalar(select(func.count()).select_from(model)) or 0)
        for model in MODELS
    }


def _tree(root: Path) -> list[tuple[str, int]]:
    if not root.exists():
        return []
    return sorted(
        (path.relative_to(root).as_posix(), path.stat().st_size)
        for path in root.rglob("*")
        if path.is_file()
    )


def _state(db, files: Path) -> dict:
    db.rollback()
    committed = db.scalars(
        select(AcademicImportBatch).where(AcademicImportBatch.status == "committed")
    ).all()
    return {
        "counts": _counts(db),
        "committed": sorted(
            (batch.user_id, batch.kind, batch.term, batch.scope, batch.result_revision)
            for batch in committed
        ),
        "max_revision": int(
            db.scalar(
                select(func.max(AcademicImportBatch.result_revision)).where(
                    AcademicImportBatch.status == "committed"
                )
            )
            or 0
        ),
        "files": _tree(files),
    }


def _schedule(**overrides) -> dict:
    record = {
        "course_name": "合成课表课程",
        "teacher": "合成教师",
        "location": "A101",
        "weekday": 1,
        "section_start": 1,
        "section_end": 2,
        "weeks": [1, 2, 3],
        "term": TERM,
    }
    record.update(overrides)
    return record


def _grade(**overrides) -> dict:
    record = {
        "course_name": "合成成绩课程",
        "course_kind": "必修",
        "credit": "2",
        "score_raw": "90",
        "gpa": "4.0",
        "term": TERM,
    }
    record.update(overrides)
    return record


def _preview_body(
    *,
    kind: str = "schedule",
    records: list[dict] | None = None,
    raw_text: str | None = None,
    source_format: str = "json",
    scope: str = "partial",
    term: str = TERM,
    replaces_batch_id: int | None = None,
) -> dict:
    body = {
        "kind": kind,
        "term": term,
        "source_profile": "p1_template",
        "source_format": source_format,
        "scope": scope,
        "records": records,
        "raw_text": raw_text,
    }
    if replaces_batch_id is not None:
        body["replaces_batch_id"] = replaces_batch_id
    return body


def _preview(client, headers, **kwargs):
    return client.post(f"{API}/academics/imports", json=_preview_body(**kwargs), headers=headers)


def _commit_body(
    batch: dict,
    *,
    key: str = "b08-commit-key",
    scope: str | None = None,
    expected: int | None = None,
    preview_hash: str | None = None,
    confirmation: bool = True,
) -> dict:
    return {
        "expected_revision": batch["base_revision"] if expected is None else expected,
        "preview_hash": batch["preview_hash"] if preview_hash is None else preview_hash,
        "idempotency_key": key,
        "explicit_confirmation": confirmation,
        "scope": batch["scope"] if scope is None else scope,
    }


def _commit(client, headers, batch: dict, **kwargs):
    return client.post(
        f"{API}/academics/imports/{batch['batch_id']}/commit",
        json=_commit_body(batch, **kwargs),
        headers=headers,
    )


def _service_preview(
    db,
    user_id: int,
    records: list[dict],
    *,
    kind: str = "schedule",
    scope: str = "partial",
    term: str = TERM,
    replaces_batch_id: int | None = None,
) -> dict:
    envelope = _preview_body(
        kind=kind,
        records=None,
        source_format="json",
        scope=scope,
        term=term,
        replaces_batch_id=replaces_batch_id,
    )
    wrapped = [(record, f"records[{index}]") for index, record in enumerate(records)]
    result = service.create_preview(
        SimpleNamespace(user_id=user_id), db, envelope=envelope, raw_records=wrapped
    )
    db.commit()
    return result


# ---------------------------------------------------------------------------
# c6① 认证 / CSRF
# ---------------------------------------------------------------------------
def test_c6_1_auth_and_csrf_required_for_preview_and_commit(client, db_session):
    _make_user(db_session)
    body = _preview_body(records=[_schedule()])
    anonymous = client.post(f"{API}/academics/imports", json=body)
    assert anonymous.status_code == 401
    anonymous_commit = client.post(f"{API}/academics/imports/1/commit", json={})
    assert anonymous_commit.status_code == 401

    login = __import__('tests.owner_support', fromlist=['launch_response']).launch_response(client, "b08_import")
    assert login.status_code == 200
    no_csrf = {"Origin": BROWSER}
    preview = client.post(f"{API}/academics/imports", json=body, headers=no_csrf)
    assert preview.status_code == 403
    assert preview.json()["code"] == "CSRF_INVALID"
    commit = client.post(f"{API}/academics/imports/1/commit", json={}, headers=no_csrf)
    assert commit.status_code == 403
    assert commit.json()["code"] == "CSRF_INVALID"
    db_session.rollback()
    assert _counts(db_session) == {
        "academic_import_batch": 0,
        "academic_import_record": 0,
        "academic_import_audit": 0,
        "course_meeting": 0,
        "grade_attempt": 0,
        "mutation_record": 0,
    }


# ---------------------------------------------------------------------------
# c6② 首次 preview → commit 全量成功
# ---------------------------------------------------------------------------
def test_c6_2_preview_then_commit_persists_facts_and_audit(client, db_session, b01_files_dir):
    user = _make_user(db_session)
    headers = _login(client)
    preview = _preview(client, headers, records=[_schedule()])
    assert preview.status_code == 200, preview.text
    batch = preview.json()
    assert batch["status"] == "previewed"
    assert batch["base_revision"] == 0
    assert batch["record_count"] == 1
    assert batch["identity_status"] == "user_attested"
    assert batch["adapter_version"] == "p1-v1"
    assert batch["records"][0]["course_name"] == "合成课表课程"
    assert batch["expires_at"]

    before_files = _tree(Path(b01_files_dir))
    commit = _commit(client, headers, batch, key="c6-2-first")
    assert commit.status_code == 200, commit.text
    assert commit.json() == {"committed": True, "record_count": 1, "revision": 1}
    assert _tree(Path(b01_files_dir)) == before_files

    db_session.rollback()
    meeting = db_session.scalars(
        select(CourseMeeting).where(CourseMeeting.user_id == user.id)
    ).one()
    assert (meeting.term, meeting.course_name, meeting.weekday) == (TERM, "合成课表课程", 1)
    assert (meeting.section_start, meeting.section_end) == (1, 2)
    assert meeting.weeks_csv == "1,2,3"
    batch_row = db_session.get(AcademicImportBatch, batch["batch_id"])
    assert (batch_row.status, batch_row.result_revision) == ("committed", 1)
    actions = db_session.scalars(
        select(AcademicImportAudit.action).order_by(AcademicImportAudit.id)
    ).all()
    assert actions == ["preview", "commit"]
    mutation = db_session.get(
        MutationRecord, (user.id, COMMIT_ACTION, "c6-2-first")
    )
    assert mutation is not None and mutation.result_json


# ---------------------------------------------------------------------------
# c6③ 拒绝矩阵与零增量快照
# ---------------------------------------------------------------------------
def test_c6_3_commit_rejection_matrix_has_zero_increments(client, db_session, b01_files_dir):
    user = _make_user(db_session)
    headers = _login(client)
    preview = _preview(client, headers, records=[_schedule()])
    batch = preview.json()
    files = Path(b01_files_dir)

    cases: list[tuple[str, dict, int, str]] = []
    cases.append(("confirmation", _commit_body(batch, key="c6-3-a", confirmation=False), 422, "CONFIRMATION_REQUIRED"))
    cases.append(("old-revision", _commit_body(batch, key="c6-3-b", expected=1), 409, "REVISION_CONFLICT"))
    cases.append(
        ("bad-hash", _commit_body(batch, key="c6-3-c", preview_hash="0" * 64), 409, "PREVIEW_HASH_MISMATCH")
    )
    cases.append(("scope", _commit_body(batch, key="c6-3-d", scope="full"), 409, "SCOPE_MISMATCH"))
    payload = _commit_body(batch, key="c6-3-e")
    payload["records"] = [_schedule()]
    cases.append(("payload", payload, 422, "COMMIT_PAYLOAD_FORBIDDEN"))
    long_key = _commit_body(batch, key="x" * 81)
    cases.append(("long-key", long_key, 422, "FIELD_TOO_LONG"))
    missing = _commit_body(batch, key="c6-3-f")
    missing.pop("preview_hash")
    cases.append(("missing", missing, 422, "MISSING_FIELD"))
    unknown = _commit_body(batch, key="c6-3-g")
    unknown["extra"] = 1
    cases.append(("unknown", unknown, 422, "UNKNOWN_FIELD"))

    for label, body, status, code in cases:
        before = _state(db_session, files)
        response = client.post(
            f"{API}/academics/imports/{batch['batch_id']}/commit", json=body, headers=headers
        )
        assert response.status_code == status, (label, response.text)
        assert response.json()["code"] == code, (label, response.text)
        assert _state(db_session, files) == before, label

    before = _state(db_session, files)
    not_found = client.post(
        f"{API}/academics/imports/999999/commit",
        json=_commit_body(batch, key="c6-3-404"),
        headers=headers,
    )
    assert not_found.status_code == 404 and not_found.json()["code"] == "BATCH_NOT_FOUND"
    assert _state(db_session, files) == before

    other = _make_user(db_session, "b08_import_other")
    other_batch = _service_preview(db_session, other.id, [_schedule(course_name="他人课程")])
    before = _state(db_session, files)
    foreign = client.post(
        f"{API}/academics/imports/{other_batch['batch_id']}/commit",
        json=_commit_body(other_batch, key="c6-3-foreign"),
        headers=headers,
    )
    assert foreign.status_code == 404 and foreign.json()["code"] == "BATCH_NOT_FOUND"
    assert _state(db_session, files) == before

    expired = _service_preview(db_session, user.id, [_schedule(course_name="过期课程")])
    row = db_session.get(AcademicImportBatch, expired["batch_id"])
    row.expires_at = datetime(2000, 1, 1)
    db_session.commit()
    before = _state(db_session, files)
    stale = client.post(
        f"{API}/academics/imports/{expired['batch_id']}/commit",
        json=_commit_body(expired, key="c6-3-expired"),
        headers=headers,
    )
    assert stale.status_code == 409 and stale.json()["code"] == "BATCH_EXPIRED"
    assert _state(db_session, files) == before

    bad_type = client.post(
        f"{API}/academics/imports/{batch['batch_id']}/commit",
        content=b"{}",
        headers={**headers, "Content-Type": "text/plain"},
    )
    assert bad_type.status_code == 415 and bad_type.json()["code"] == "UNSUPPORTED_CONTENT_TYPE"


def test_c6_3_committed_batch_is_terminal(client, db_session, b01_files_dir):
    _make_user(db_session)
    headers = _login(client)
    batch = _preview(client, headers, records=[_schedule()]).json()
    assert _commit(client, headers, batch, key="c6-3-terminal").status_code == 200
    before = _state(db_session, Path(b01_files_dir))
    again = _commit(client, headers, batch, key="c6-3-terminal-2")
    assert again.status_code == 409 and again.json()["code"] == "BATCH_ALREADY_COMMITTED"
    assert _state(db_session, Path(b01_files_dir)) == before


# ---------------------------------------------------------------------------
# c6④ 幂等回放 / 同键异内容
# ---------------------------------------------------------------------------
def test_c6_4_replay_returns_first_result_and_diff_content_conflicts(
    client, db_session, b01_files_dir
):
    _make_user(db_session)
    headers = _login(client)
    batch = _preview(client, headers, records=[_schedule()]).json()
    first = _commit(client, headers, batch, key="c6-4-replay")
    assert first.status_code == 200, first.text
    before = _state(db_session, Path(b01_files_dir))

    replay = _commit(client, headers, batch, key="c6-4-replay")
    assert replay.status_code == 200
    assert replay.json() == first.json()
    assert _state(db_session, Path(b01_files_dir)) == before

    conflict = _commit(client, headers, batch, key="c6-4-replay", scope="full")
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "MUTATION_KEY_CONFLICT"
    assert _state(db_session, Path(b01_files_dir)) == before


# ---------------------------------------------------------------------------
# c6⑤ CAS：两个真实连接，恰一个成功
# ---------------------------------------------------------------------------
def test_c6_5_concurrent_commits_one_wins_one_revision_conflict(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    partial = _preview(
        client, headers, records=[_schedule(course_name="并发 partial")], scope="partial"
    ).json()
    full = _preview(
        client,
        headers,
        records=[_schedule(course_name="并发 full", weekday=2)],
        scope="full",
    ).json()
    assert partial["base_revision"] == 0 and full["base_revision"] == 0

    barrier = threading.Barrier(2)
    results: list[tuple[str, object]] = []

    def worker(batch: dict, key: str) -> None:
        db = SessionLocal()
        try:
            barrier.wait(timeout=20)
            result = service.commit_import(
                SimpleNamespace(user_id=user.id),
                db,
                batch["batch_id"],
                _commit_body(batch, key=key),
            )
            db.commit()
            results.append(("ok", result))
        except AppError as exc:
            db.rollback()
            results.append(("err", exc.code))
        except BaseException as exc:  # noqa: BLE001 - 失败必须原样暴露
            db.rollback()
            results.append(("boom", repr(exc)))
        finally:
            db.close()

    threads = [
        threading.Thread(target=worker, args=(partial, "c6-5-partial")),
        threading.Thread(target=worker, args=(full, "c6-5-full")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=40)
    assert not any(thread.is_alive() for thread in threads)
    assert sorted(kind for kind, _ in results) == ["err", "ok"], results
    errors = [value for kind, value in results if kind == "err"]
    assert errors == ["REVISION_CONFLICT"], results

    db_session.rollback()
    committed = db_session.scalars(
        select(AcademicImportBatch).where(
            AcademicImportBatch.user_id == user.id,
            AcademicImportBatch.status == "committed",
        )
    ).all()
    assert len(committed) == 1
    assert committed[0].result_revision == 1
    statuses = {
        row.id: row.status
        for row in db_session.scalars(
            select(AcademicImportBatch).where(
                AcademicImportBatch.id.in_([partial["batch_id"], full["batch_id"]])
            )
        )
    }
    assert sorted(statuses.values()) == ["committed", "previewed"]


# ---------------------------------------------------------------------------
# c6⑥ 两个切点全回滚
# ---------------------------------------------------------------------------
def _cutpoint_client() -> TestClient:
    return TestClient(app, base_url='http://127.0.0.1:8000', raise_server_exceptions=False)


@pytest.mark.parametrize("cutpoint", ["facts", "finish"])
def test_c6_6_cutpoint_rolls_back_everything(client, db_session, b01_files_dir, monkeypatch, cutpoint):
    user = _make_user(db_session)
    headers = _login(client)
    batch = _preview(client, headers, records=[_schedule(course_name="切点课程")]).json()
    files = Path(b01_files_dir)
    before = _state(db_session, files)

    def boom() -> None:
        raise RuntimeError(f"cutpoint-{cutpoint}")

    if cutpoint == "facts":
        monkeypatch.setattr(service, "_checkpoint_after_facts", boom)
    else:
        monkeypatch.setattr(service, "_checkpoint_after_finish", boom)

    reduced = _cutpoint_client()
    try:
        reduced_headers = _login(reduced)
        response = reduced.post(
            f"{API}/academics/imports/{batch['batch_id']}/commit",
            json=_commit_body(batch, key=f"c6-6-{cutpoint}"),
            headers=reduced_headers,
        )
        assert response.status_code == 500
    finally:
        reduced.close()

    after = _state(db_session, files)
    assert after["counts"] == before["counts"]
    assert after["committed"] == before["committed"]
    assert after["max_revision"] == before["max_revision"]
    assert after["files"] == before["files"]
    assert db_session.get(AcademicImportBatch, batch["batch_id"]).status == "previewed"
    assert db_session.scalars(
        select(CourseMeeting).where(CourseMeeting.user_id == user.id)
    ).all() == []
    assert db_session.get(MutationRecord, (user.id, COMMIT_ACTION, f"c6-6-{cutpoint}")) is None
    actions = db_session.scalars(select(AcademicImportAudit.action)).all()
    assert "commit" not in actions


# ---------------------------------------------------------------------------
# c6⑦ 局部 upsert / 全量替换 / attempt 去重 / 行序不变量
# ---------------------------------------------------------------------------
def test_c6_7_partial_upsert_keeps_row_id_and_full_replaces(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    first = _preview(
        client,
        headers,
        records=[_schedule(course_name="更新课程", section_end=2, location="A101")],
    ).json()
    assert _commit(client, headers, first, key="c6-7-1").json()["revision"] == 1
    db_session.rollback()
    original = db_session.scalars(
        select(CourseMeeting).where(CourseMeeting.user_id == user.id)
    ).one()
    original_id = original.id

    second = _preview(
        client,
        headers,
        records=[
            _schedule(
                course_name="更新课程",
                section_end=4,
                location="B202",
                teacher="新教师",
            )
        ],
    ).json()
    assert second["base_revision"] == 1
    assert _commit(client, headers, second, key="c6-7-2").json()["revision"] == 2
    db_session.rollback()
    rows = db_session.scalars(
        select(CourseMeeting).where(CourseMeeting.user_id == user.id)
    ).all()
    assert len(rows) == 1
    assert rows[0].id == original_id
    assert (rows[0].section_end, rows[0].location, rows[0].teacher) == (4, "B202", "新教师")

    third = _preview(
        client,
        headers,
        records=[_schedule(course_name="全量新课程", weekday=3)],
        scope="full",
    ).json()
    assert third["base_revision"] == 2
    assert _commit(client, headers, third, key="c6-7-3").json()["revision"] == 3
    db_session.rollback()
    rows = db_session.scalars(
        select(CourseMeeting).where(CourseMeeting.user_id == user.id)
    ).all()
    assert [(row.course_name, row.weekday) for row in rows] == [("全量新课程", 3)]
    assert (rows[0].location, rows[0].teacher) == ("A101", "合成教师")


def test_c6_7_grade_attempt_dedupe_and_row_order_invariance(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    final = _grade(course_name="成绩课程", score_raw="80", attempt_key="final")
    midterm = _grade(course_name="成绩课程", score_raw="70", attempt_key="midterm")
    forward = _preview(client, headers, kind="grades", records=[final, midterm]).json()
    backward = _preview(client, headers, kind="grades", records=[midterm, final]).json()
    assert forward["preview_hash"] == backward["preview_hash"]
    assert [(item["attempt_key"], item["score_raw"]) for item in forward["records"]] == [
        ("final", "80"),
        ("midterm", "70"),
    ]

    assert _commit(client, headers, forward, key="c6-7-attempts").status_code == 200
    db_session.rollback()
    rows = db_session.scalars(
        select(GradeAttempt).where(GradeAttempt.user_id == user.id)
    ).all()
    assert {(row.attempt_key, row.score_raw) for row in rows} == {
        ("final", "80"),
        ("midterm", "70"),
    }

    default_first = _preview(
        client,
        headers,
        kind="grades",
        records=[_grade(course_name="默认尝试", score_raw="60")],
    ).json()
    assert _commit(client, headers, default_first, key="c6-7-default-1").status_code == 200
    db_session.rollback()
    default_row = db_session.scalars(
        select(GradeAttempt).where(
            GradeAttempt.user_id == user.id,
            GradeAttempt.course_name == "默认尝试",
        )
    ).one()
    default_id = default_row.id
    assert default_row.attempt_key == "default"

    default_second = _preview(
        client,
        headers,
        kind="grades",
        records=[_grade(course_name="默认尝试", score_raw="95")],
    ).json()
    assert _commit(client, headers, default_second, key="c6-7-default-2").status_code == 200
    db_session.rollback()
    rows = db_session.scalars(
        select(GradeAttempt).where(
            GradeAttempt.user_id == user.id,
            GradeAttempt.course_name == "默认尝试",
        )
    ).all()
    assert len(rows) == 1 and rows[0].id == default_id
    assert str(rows[0].score_raw) == "95"


# ---------------------------------------------------------------------------
# c6⑧ replaces_batch_id
# ---------------------------------------------------------------------------
def test_c6_8_replaces_supersedes_and_terminal_rules(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    old = _preview(client, headers, records=[_schedule(course_name="旧预览")]).json()
    new = _preview(
        client,
        headers,
        records=[_schedule(course_name="新预览")],
        replaces_batch_id=old["batch_id"],
    ).json()
    db_session.rollback()
    assert db_session.get(AcademicImportBatch, old["batch_id"]).status == "superseded"
    assert db_session.get(AcademicImportBatch, new["batch_id"]).status == "previewed"

    rejected = _commit(client, headers, old, key="c6-8-old")
    assert rejected.status_code == 409 and rejected.json()["code"] == "BATCH_SUPERSEDED"
    assert _commit(client, headers, new, key="c6-8-new").status_code == 200

    terminal = _preview(
        client,
        headers,
        records=[_schedule(course_name="已提交后编辑")],
        replaces_batch_id=new["batch_id"],
    )
    assert terminal.status_code == 409 and terminal.json()["code"] == "BATCH_NOT_EDITABLE"

    other = _make_user(db_session, "b08_import_other")
    other_batch = _service_preview(db_session, other.id, [_schedule(course_name="他人的预览")])
    foreign = _preview(
        client,
        headers,
        records=[_schedule(course_name="非法替换")],
        replaces_batch_id=other_batch["batch_id"],
    )
    assert foreign.status_code == 404 and foreign.json()["code"] == "BATCH_NOT_FOUND"
    db_session.rollback()
    assert db_session.get(AcademicImportBatch, other_batch["batch_id"]).status == "previewed"


# ---------------------------------------------------------------------------
# c6⑨ 身份来源字段与字符串值
# ---------------------------------------------------------------------------
def test_c6_9_identity_keys_forbidden_in_envelope_record_and_meta(client, db_session):
    _make_user(db_session)
    headers = _login(client)
    envelope = _preview_body(records=[_schedule()])
    envelope["identity_status"] = "user_attested"
    envelope["bogus"] = 1
    response = client.post(f"{API}/academics/imports", json=envelope, headers=headers)
    assert response.status_code == 422
    assert response.json()["code"] == "IDENTITY_SOURCE_FORBIDDEN"

    record = _schedule()
    record["matched"] = True
    record["unknown_record_key"] = "x"
    response = _preview(client, headers, records=[record])
    assert response.status_code == 422
    assert response.json()["code"] == "IDENTITY_SOURCE_FORBIDDEN"

    meta = _preview_body(records=None)
    meta["source_type"] = "browser"
    meta["unknown_meta_key"] = "x"
    response = client.post(
        f"{API}/academics/imports",
        files={
            "meta": (None, json.dumps(meta).encode("utf-8")),
            "file": ("x.csv", b"a,b\n1,2", "text/csv"),
        },
        headers=headers,
    )
    assert response.status_code == 422
    assert response.json()["code"] == "IDENTITY_SOURCE_FORBIDDEN"

    batch = _preview(
        client,
        headers,
        records=[
            _schedule(
                course_name="identity_status",
                teacher="matched",
                location="browser_observed",
            )
        ],
    ).json()
    assert batch["records"][0]["course_name"] == "identity_status"
    assert _commit(client, headers, batch, key="c6-9-values").status_code == 200


# ---------------------------------------------------------------------------
# c6⑩ >1 MiB HTML 上传：零临时文件
# ---------------------------------------------------------------------------
def test_c6_10_large_html_upload_creates_no_temp_files(client, db_session, monkeypatch, tmp_path):
    _make_user(db_session)
    headers = _login(client)
    isolated = tmp_path / "temp-isolated"
    isolated.mkdir()
    created: list[str] = []
    real_mkstemp = tempfile.mkstemp
    real_mkdtemp = tempfile.mkdtemp

    def forbidden_mkstemp(*args, **kwargs):
        created.append("mkstemp")
        raise AssertionError("upload path must not create temp files")

    def forbidden_mkdtemp(*args, **kwargs):
        created.append("mkdtemp")
        raise AssertionError("upload path must not create temp directories")

    def forbidden_named(*args, **kwargs):
        created.append("NamedTemporaryFile")
        raise AssertionError("upload path must not create NamedTemporaryFile")

    def forbidden_temporary(*args, **kwargs):
        created.append("TemporaryFile")
        raise AssertionError("upload path must not create TemporaryFile")

    class ForbiddenSpooled:
        def __init__(self, *args, **kwargs):
            created.append("SpooledTemporaryFile")
            raise AssertionError("upload path must not create SpooledTemporaryFile")

    monkeypatch.setattr(tempfile, "tempdir", str(isolated))
    monkeypatch.setattr(tempfile, "mkstemp", forbidden_mkstemp)
    monkeypatch.setattr(tempfile, "mkdtemp", forbidden_mkdtemp)
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", forbidden_named)
    monkeypatch.setattr(tempfile, "TemporaryFile", forbidden_temporary)
    monkeypatch.setattr(tempfile, "SpooledTemporaryFile", ForbiddenSpooled)

    html = b"<!DOCTYPE html><html><body>" + b"A" * (1024 * 1024 + 64) + b"</body></html>"
    response = client.post(
        f"{API}/academics/imports",
        files={
            "meta": (None, json.dumps(_preview_body(records=None, source_format="csv")).encode("utf-8")),
            "file": ("notes.csv", html, "text/csv"),
        },
        headers=headers,
    )
    assert response.status_code == 400, response.text
    assert response.json()["code"] == "HTML_CONTENT_FORBIDDEN"
    assert created == []
    assert list(isolated.iterdir()) == []
    assert _tree(isolated) == []


# ---------------------------------------------------------------------------
# c6⑪ scope / term 一致性
# ---------------------------------------------------------------------------
def test_c6_11_scope_and_row_term_mismatch(client, db_session):
    _make_user(db_session)
    headers = _login(client)
    mismatch = _preview(client, headers, records=[_schedule(term="2025-2026-2")])
    assert mismatch.status_code == 422
    assert mismatch.json()["code"] == "TERM_MISMATCH"

    batch = _preview(client, headers, records=[_schedule()]).json()
    response = _commit(client, headers, batch, key="c6-11-scope", scope="full")
    assert response.status_code == 409 and response.json()["code"] == "SCOPE_MISMATCH"
    assert db_session.get(AcademicImportBatch, batch["batch_id"]).status == "previewed"


# ---------------------------------------------------------------------------
# c6⑫ 同键变更属性仍更新同一行
# ---------------------------------------------------------------------------
def test_c6_12_same_key_attribute_changes_update_same_row(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    first = _preview(
        client, headers, records=[_schedule(course_name="同键课程", location="A101", section_end=2)]
    ).json()
    assert _commit(client, headers, first, key="c6-12-1").status_code == 200
    db_session.rollback()
    row_id = db_session.scalars(
        select(CourseMeeting).where(CourseMeeting.user_id == user.id)
    ).one().id

    second = _preview(
        client, headers, records=[_schedule(course_name="同键课程", location="C303", section_end=3)]
    ).json()
    assert _commit(client, headers, second, key="c6-12-2").status_code == 200
    db_session.rollback()
    rows = db_session.scalars(
        select(CourseMeeting).where(CourseMeeting.user_id == user.id)
    ).all()
    assert len(rows) == 1 and rows[0].id == row_id
    assert (rows[0].location, rows[0].section_end) == ("C303", 3)


# ---------------------------------------------------------------------------
# c6⑬ 原始字符串保真
# ---------------------------------------------------------------------------
def test_c6_13_original_strings_preserved_in_json_and_db(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    name = "  +Intro to Cookie  "
    score = " +90 "
    batch = _preview(
        client,
        headers,
        kind="grades",
        records=[_grade(course_name=name, score_raw=score, credit="2.50")],
    ).json()
    assert batch["records"][0]["course_name"] == name
    assert batch["records"][0]["score_raw"] == score
    assert _commit(client, headers, batch, key="c6-13").status_code == 200
    db_session.rollback()
    row = db_session.scalars(
        select(GradeAttempt).where(GradeAttempt.user_id == user.id)
    ).one()
    assert row.course_name == name
    assert row.score_raw == score
    assert str(row.credit) == "2.50"
    assert str(row.score_numeric) == "90.00"


def test_c6_13_optional_whitespace_only_strings_are_preserved(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    teacher = " \t "
    location = "  "
    batch = _preview(
        client,
        headers,
        records=[_schedule(teacher=teacher, location=location)],
    ).json()
    assert batch["records"][0]["teacher"] == teacher
    assert batch["records"][0]["location"] == location
    commit = _commit(client, headers, batch, key="c6-13-whitespace")
    assert commit.status_code == 200, commit.text
    db_session.rollback()
    row = db_session.scalars(
        select(CourseMeeting).where(CourseMeeting.user_id == user.id)
    ).one()
    assert row.teacher == teacher
    assert row.location == location


# ---------------------------------------------------------------------------
# c6⑭ 服务端派生 score_numeric / attempt_key 默认
# ---------------------------------------------------------------------------
def test_c6_14_score_derivation_rules_and_attempt_default(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    conflict = _preview(
        client,
        headers,
        kind="grades",
        records=[_grade(score_raw="90", score_numeric=80)],
    )
    assert conflict.status_code == 422
    assert conflict.json()["code"] == "SCORE_DERIVATION_CONFLICT"

    null_conflict = _preview(
        client,
        headers,
        kind="grades",
        records=[_grade(score_raw="90", score_numeric=None)],
    )
    assert null_conflict.status_code == 422
    assert null_conflict.json()["code"] == "SCORE_DERIVATION_CONFLICT"

    accepted = _preview(
        client,
        headers,
        kind="grades",
        records=[_grade(score_raw="优秀", score_numeric=None)],
    )
    assert accepted.status_code == 200, accepted.text
    record = accepted.json()["records"][0]
    assert record["score_numeric"] is None
    assert record["attempt_key"] == "default"
    assert _commit(client, headers, accepted.json(), key="c6-14-nonnumeric").status_code == 200
    db_session.rollback()
    row = db_session.scalars(
        select(GradeAttempt).where(GradeAttempt.user_id == user.id)
    ).one()
    assert row.score_numeric is None
    assert row.score_raw == "优秀"
    assert row.attempt_key == "default"


# ---------------------------------------------------------------------------
# c6⑮ claim 之后的 SQLite 锁错误：409、回滚、Session 可复用
# ---------------------------------------------------------------------------
def test_c6_15_lock_error_maps_to_409_without_pending_rollback(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    batch = _preview(
        client, headers, records=[_schedule(course_name="锁冲突 HTTP 课程")]
    ).json()

    def database_busy(cursor, statement, parameters, context):
        if statement.lstrip().upper().startswith("INSERT INTO COURSE_MEETING"):
            exc = sqlite3.OperationalError("database is locked")
            exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise exc

    event.listen(engine, "do_execute", database_busy)
    try:
        response = _commit(client, headers, batch, key="c6-15-http")
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "IMPORT_RETRY_LATER", response.text
        db_session.rollback()
        assert db_session.scalar(select(func.count()).select_from(CourseMeeting)) == 0
        assert db_session.scalar(select(func.count()).select_from(MutationRecord)) == 0
        current = db_session.get(AcademicImportBatch, batch["batch_id"])
        assert current.status == "previewed"
        assert current.result_revision is None

        direct_batch = _preview(
            client, headers, records=[_schedule(course_name="锁冲突 direct 课程")]
        ).json()
        with SessionLocal() as db:
            with pytest.raises(AppError) as caught:
                service.commit_import(
                    SimpleNamespace(user_id=user.id),
                    db,
                    direct_batch["batch_id"],
                    _commit_body(direct_batch, key="c6-15-direct"),
                )
            assert (caught.value.status_code, caught.value.code) == (
                409,
                "IMPORT_RETRY_LATER",
            )
            # 处理函数必须已经 rollback；这里查询不得再抛 PendingRollbackError。
            db.rollback()
            assert db.scalar(select(func.count()).select_from(CourseMeeting)) == 0
            assert db.scalar(select(func.count()).select_from(MutationRecord)) == 0
    finally:
        event.remove(engine, "do_execute", database_busy)


def test_c6_15_post_claim_batch_and_record_read_locks_map_to_409(client, db_session):
    user = _make_user(db_session)
    headers = _login(client)
    for phase, prefix in (
        ("batch_read", "SELECT ACADEMIC_IMPORT_BATCH.ID"),
        ("record_read", "SELECT ACADEMIC_IMPORT_RECORD.ID"),
    ):
        batch = _preview(
            client, headers, records=[_schedule(course_name=f"读取锁-{phase}")]
        ).json()

        def database_busy(cursor, statement, parameters, context, target=prefix):
            upper = " ".join(statement.upper().split())
            if upper.startswith(target):
                exc = sqlite3.OperationalError("database is locked")
                exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
                raise exc

        event.listen(engine, "do_execute", database_busy)
        try:
            response = _commit(client, headers, batch, key=f"c6-15-read-{phase}")
        finally:
            event.remove(engine, "do_execute", database_busy)

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "IMPORT_RETRY_LATER", response.text
        db_session.rollback()
        assert db_session.scalar(select(func.count()).select_from(CourseMeeting)) == 0
        assert (
            db_session.scalar(
                select(func.count())
                .select_from(MutationRecord)
                .where(MutationRecord.key == f"c6-15-read-{phase}")
            )
            == 0
        )
        current = db_session.get(AcademicImportBatch, batch["batch_id"])
        assert current.status == "previewed"
        assert current.result_revision is None


def test_c6_15_route_final_commit_lock_maps_to_409(client, db_session, monkeypatch):
    _make_user(db_session)
    headers = _login(client)
    batch = _preview(
        client, headers, records=[_schedule(course_name="最终提交锁")]
    ).json()

    original_commit = Session.commit

    def database_busy_commit(self):
        exc = sqlite3.OperationalError("database is locked")
        exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise OperationalError("COMMIT", {}, exc)

    monkeypatch.setattr(Session, "commit", database_busy_commit)
    try:
        response = _commit(client, headers, batch, key="c6-15-route-commit")
    finally:
        monkeypatch.setattr(Session, "commit", original_commit)

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "IMPORT_RETRY_LATER", response.text
    db_session.rollback()
    assert db_session.scalar(select(func.count()).select_from(CourseMeeting)) == 0
    assert db_session.scalar(select(func.count()).select_from(MutationRecord)) == 0
    current = db_session.get(AcademicImportBatch, batch["batch_id"])
    assert current.status == "previewed"
    assert current.result_revision is None
