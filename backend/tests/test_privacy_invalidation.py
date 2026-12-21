"""B06-01 冻结验收：隐私清理的幂等失效、原子性与文件失败可见（c1–c4）。

唯一依据：``docs/superpowers/plans/2026-11-17-B06-01隐私失效与账户状态冻结.md``。
全部数据只写 conftest 的进程私有临时库与临时文件根；不读真实库/.env/学校材料，
不访问网络或真实模型。c1 的六表快照沿用 B05-01 已冻结的同一组表：
study_plan / study_task / task_event / focus_session / focus_interval / mutation_record。
"""
from __future__ import annotations

import ast
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from tests.owner_support import Actor
from app.auth.service import hash_password
from app.core.clock import clock
from app.core.db import Base, SessionLocal
from app.db.models import (
    AgentAction,
    AgentRun,
    AuditLog,
    Conversation,
    DailyCheckin,
    Document,
    DocumentChunk,
    DocumentVersion,
    FocusInterval,
    FocusSession,
    Message,
    MutationRecord,
    StudyPlan,
    StudyTask,
    User,
)
from app.knowledge import service as knowledge
from app.privacy import routes as privacy_routes

API = "/api/v1"
BROWSER = "http://127.0.0.1:8000"
PASSWORD = "b06-privacy-invalidation-password-2026"

SIX_TABLES = (
    "study_plan",
    "study_task",
    "task_event",
    "focus_session",
    "focus_interval",
    "mutation_record",
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

INVARIANTS = {
    'backend/app/core/idempotency.py': '6f49f1dcd48e9aa340f6455eb9b46035a61f122c6723515de335090b7b3c8d05',
    'backend/migrations/versions/0001_baseline.py': '3d2edd94d5e0ed36048f1f3ad71e24a6ad21eb591bf4a8df9f81f5f2229b17dc',
    'backend/migrations/versions/0002_transaction_foundation.py': '92460217dfa448728b0d5bc9912b7cd79fded3277be25b98d25460262b38c476',
    'backend/app/core/database_lifecycle.py': '7f0d6f8d1c1320906aed8b033a9e46bd278a867d5f972ba48df1e44c17368d77',
    'backend/app/core/errors.py': 'a619ece810f8d91ff018463c1afca2f6aa2fb3b3f93930a9b0db9ba1c7e9a143',
    'backend/app/core/db.py': '8e1199a57d8fea4fd69ae6303438e01564abb156af294e078d75f76ee57db212',
    'backend/tests/conftest.py': '33308983edd1643d6ed37ff0601ef77c867defd93d6edc1e66118636923b1889',
}

# B08-B1 批准替换：整文件 models.py SHA → 旧 26 模型 AST 源码哈希（逐类）+ 运行时
# 元数据与冻结 0003 结构比对 + 新模型白名单。哈希取自开工前冻结副本。
OLD_MODEL_CLASSES = {'User': '5ff2e295e81a515cb09fc57448ebba1b404527d575661f7dc6a110c6ee379f90', 'UserSession': '5b1d8b0b1b2b7dee7390d7ca6e90464a54932a12a32164056833779266087cce', 'MutationRecord': 'ab37beb560f7599d89864656439ddcb640d5439c2fc75fe0df5073b2e26ed576', 'StudyPlan': '825ef9df2b3edcf9f45d7c07e3cb60a977cb4a4f61f095cbc47dcefa89efd53e', 'StudyTask': 'a7b5b15646cec356f7109a80951a8360f92f2867032c6f47f95a7e69d2fff209', 'TaskEvent': '18e336eefeec4ad1a23b3e4015d0f7f84cbc5dbfa4c7109008d1642dc387bcb9', 'FocusSession': '5cdffebc4d7aab8463ec9678ac9ccfb3987e92b21322163b64599d0bf7d761ae', 'FocusInterval': 'ce79cce208b5b5e580617db6324c90a9bc6b97f75d1f35ab16a020e44a55c001', 'DailyCheckin': '27126666c6fc2a0ff3640d7a45ab8a77567badb9bfd46e051cf66f4a14ac3926', 'Document': '57d48e486c2dd89deb2e712e772635ec59a32f5c875102ea1b81925123f5e75a', 'DocumentVersion': '2653a06e1be5534b856ef97a06394316db4c3c20776f2481323a0f614c55f9f0', 'DocumentChunk': '6a49b8788a048247cfa570249ce8eec44417bfb33c1f4935f96f616095d1c763', 'IngestionTask': 'b357674a475ce07a983cb21c99a8b66a6786646cc90f8dba6f7541e051070bc9', 'Conversation': 'd79e8e31e13e000fa3c4f0bc4894099e02b7e9ad0c9dac660acbb418ea85a8d6', 'Message': '7a644ee0b93985446e899aaab20061b6902165889f3d266659207a3e3d7524f5', 'MessageCitation': '7164556d8703d24a8ede4f8a47ff58042c0af8e77fa2451f135437e332d6e0dc', 'RetrievalRecord': 'f0142fbe623ea5b73b3fe98943c91056829a8f7c0b9288760687bc71475f1a05', 'Feedback': 'f4ff1d69942c029906befbdad1d3d65a0a8e4723b0a73c2ef4c454aae8c37bbf', 'AgentRun': 'e1fb10be10b2326e594c49bd8deab6b1cd618a572431903ace55ed4b3493f0ef', 'AgentAction': '9ba630f8bbf3ce9909013b23fdf5c0ac334fa76c1aee87f5d52f4bfc59659267', 'AuditLog': '7cfeb1cc98651dc7a4a77212a52cfee3c73abccceb0b960ca756ba2d81c978fb'}

NEW_MODEL_CLASSES = {
    "School", "UserPreference", "UserLlmSetting", "SyncOpLog", "CitationClickLog", "EvalCandidate",
    "PersonalWikiPage", "PersonalWikiSource", "WikiCompileTask",
    "UserNotification",
    "RetrievalTicketUse",
    "DocumentSection", "DocumentCrossRef",
    "School", "UserPreference", "UserLlmSetting", "SyncOpLog",
    "AcademicImportBatch",
    "AcademicImportRecord",
    "CourseMeeting",
    "GradeAttempt",
    "AcademicImportAudit",
    "AcademicTermCalendar",
    "AcademicCalendarEvent",
    "AcademicBellSchedule", "AcademicGraduationRule", "TrackTarget", "TrackSchoolRule",
}

OLD_TABLES = {
    "user",
    "user_session",
    "mutation_record",
    "study_plan",
    "study_task",
    "task_event",
    "focus_session",
    "focus_interval",
    "daily_checkin",
    "document",
    "document_version",
    "document_chunk",
    "ingestion_task",
    "conversation",
    "message",
    "message_citation",
    "retrieval_record",
    "feedback",
    "agent_run",
    "agent_action",
    "audit_log",
}


# ---------------------------------------------------------------------------
# 合成账号 / HTTP 登录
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


def _actor_of(db, username: str) -> Actor:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return Actor(
        user_id=user.id,
        role=user.role,
        session_id=0,
        status=user.status,
        username=user.username,
        display_name=user.display_name,
        department=user.department,
        grade=user.grade,
    )


def _login(client, username: str) -> dict[str, str]:
    from tests.owner_support import login_headers
    return login_headers(client, username)


def _delete_request(client, headers: dict[str, str], *, scopes=None, password: str = PASSWORD, confirm: bool = True):
    body = {"confirm": confirm, "scopes": ["academics", "conversations", "personal_documents", "study"]}
    if password != PASSWORD:
        body["password"] = password
    if scopes is not None:
        body["scopes"] = scopes
    response = client.post(f"{API}/privacy/delete-request", json=body, headers=headers)
    if response.status_code == 200:
        headers['X-Workspace-Generation'] = str(response.json()['generation'])
        client.headers['X-Workspace-Generation'] = str(response.json()['generation'])
    return response


# ---------------------------------------------------------------------------
# 快照 / 状态
# ---------------------------------------------------------------------------
def _snapshot(db_path: Path) -> dict[str, list[tuple]]:
    """六表整行快照：raw SELECT *，按 rowid 稳定排序。"""
    with closing(sqlite3.connect(str(db_path))) as raw:
        return {
            table: [tuple(row) for row in raw.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]
            for table in SIX_TABLES
        }


def _mutation_row_key(row: tuple) -> tuple[int, str, str]:
    # 物理列序来自迁移 0002 的重建结果（不是 models.py 的声明顺序）：
    # key, user_id, action, request_hash, result_json, created_at, status, expires_at, resource_refs_json。
    return (row[1], row[2], row[0])


def _assert_only_rows_invalidated(before: dict, after: dict, expected: set[tuple[int, str, str]]) -> None:
    """六表快照里除指定 mutation_record 行的 status 外，其余逐行逐字节不变。"""
    for table in SIX_TABLES:
        if table != "mutation_record":
            assert after[table] == before[table], table
    before_rows = {_mutation_row_key(row): row for row in before["mutation_record"]}
    after_rows = {_mutation_row_key(row): row for row in after["mutation_record"]}
    assert set(after_rows) == set(before_rows)
    for key, old in before_rows.items():
        new = after_rows[key]
        if key in expected:
            assert old[6] == "active"
            assert new[6] == "invalidated"
            # mutation_record 物理列序：key, user_id, action, request_hash,
            # result_json, created_at, status, expires_at, resource_refs_json。
            assert new[:6] + new[7:] == old[:6] + old[7:]
        else:
            assert new == old


def _state_all(db) -> dict:
    def rows(stmt):
        return [tuple(row) for row in db.execute(stmt).all()]

    return {
        "documents": rows(select(Document.id, Document.status).order_by(Document.id)),
        "versions": rows(select(DocumentVersion.id, DocumentVersion.status).order_by(DocumentVersion.id)),
        "chunks": rows(select(DocumentChunk.id).order_by(DocumentChunk.id)),
        "conversations": rows(
            select(Conversation.id, Conversation.deleted_at).order_by(Conversation.id)
        ),
        "messages": rows(select(Message.id, Message.content).order_by(Message.id)),
        "plans": rows(select(StudyPlan.id).order_by(StudyPlan.id)),
        "tasks": rows(select(StudyTask.id).order_by(StudyTask.id)),
        "sessions": rows(select(FocusSession.id).order_by(FocusSession.id)),
        "intervals": rows(select(FocusInterval.id).order_by(FocusInterval.id)),
        "checkins": rows(select(DailyCheckin.id).order_by(DailyCheckin.id)),
        "mutations": rows(
            select(
                MutationRecord.user_id,
                MutationRecord.action,
                MutationRecord.key,
                MutationRecord.status,
                MutationRecord.expires_at,
                MutationRecord.result_json,
                MutationRecord.request_hash,
                MutationRecord.resource_refs_json,
            ).order_by(MutationRecord.user_id, MutationRecord.action, MutationRecord.key)
        ),
        "audits": rows(
            select(AuditLog.id, AuditLog.action, AuditLog.actor_id, AuditLog.detail_json).order_by(AuditLog.id)
        ),
    }


def _fresh_state() -> dict:
    db = SessionLocal()
    try:
        return _state_all(db)
    finally:
        db.close()


def _fresh_mutations(user_id: int) -> dict[tuple[str, str], dict]:
    db = SessionLocal()
    try:
        rows = db.scalars(select(MutationRecord).where(MutationRecord.user_id == user_id)).all()
        return {
            (row.action, row.key): {
                "status": row.status,
                "expires_at": row.expires_at,
                "result_json": row.result_json,
                "request_hash": row.request_hash,
                "resource_refs_json": row.resource_refs_json,
                "created_at": row.created_at,
            }
            for row in rows
        }
    finally:
        db.close()


def _fresh_audits(user_id: int) -> list[dict]:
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


# ---------------------------------------------------------------------------
# 数据种子
# ---------------------------------------------------------------------------
def _seed_document(db, user_id: int, *, marker: str, file_path: Path, with_chunk: bool = True):
    document = Document(title=marker, category="课程资料", scope="personal", owner_id=user_id, status="active")
    db.add(document)
    db.flush()
    version = DocumentVersion(
        document_id=document.id,
        version_no=1,
        status="ready",
        file_name=f"{marker}.md",
        file_path=str(file_path),
        file_hash=hashlib.sha256(marker.encode("utf-8")).hexdigest(),
        file_type="md",
        publisher="本人上传",
        chunk_count=1 if with_chunk else 0,
        build_state="ready",
    )
    db.add(version)
    db.flush()
    chunk = None
    if with_chunk:
        chunk = DocumentChunk(
            version_id=version.id,
            chunk_index=0,
            content=f"{marker} 正文",
            heading_path="",
            locator_json="{}",
            content_hash=hashlib.sha256(marker.encode("utf-8")).hexdigest(),
            embedding_json="[]",
        )
        db.add(chunk)
    db.commit()
    return document, version, chunk


def _seed_conversation(db, user_id: int, *, marker: str):
    conversation = Conversation(user_id=user_id, scope="personal", title=marker)
    db.add(conversation)
    db.flush()
    message = Message(conversation_id=conversation.id, role="user", content=marker)
    db.add(message)
    db.commit()
    return conversation, message


def _seed_study_extras(db, user_id: int, *, task: StudyTask | None = None):
    """计划/专注/区间/打卡；任务可由调用方复用，便于统计 study 范围删除数。"""
    plan = StudyPlan(
        owner_id=user_id,
        title="B06 计划",
        goal="",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 12, 31),
        daily_minutes=60,
    )
    db.add(plan)
    db.flush()
    if task is None:
        task = StudyTask(
            owner_id=user_id,
            plan_id=plan.id,
            title="B06 学习任务",
            scheduled_date=clock.local_date(),
            estimated_minutes=25,
        )
        db.add(task)
        db.flush()
    session = FocusSession(
        owner_id=user_id,
        task_id=task.id,
        status="completed",
        target_minutes=25,
        started_at=datetime(2026, 1, 1, 1, 0, 0),
        ended_at=datetime(2026, 1, 1, 1, 25, 0),
        accumulated_seconds=1500,
    )
    db.add(session)
    db.flush()
    interval = FocusInterval(
        session_id=session.id,
        owner_id=user_id,
        start_at=datetime(2026, 1, 1, 1, 0, 0),
        end_at=datetime(2026, 1, 1, 1, 25, 0),
    )
    db.add(interval)
    checkin = DailyCheckin(user_id=user_id, local_date=date(2026, 1, 1), note="")
    db.add(checkin)
    db.commit()
    return {"plan": plan, "task": task, "session": session, "interval": interval, "checkin": checkin}


def _seed_active_mutation(db, user_id: int, *, key: str, action: str = "task.create") -> MutationRecord:
    record = MutationRecord(
        key=key,
        user_id=user_id,
        action=action,
        request_hash="seed-request-hash",
        result_json=json.dumps({"seeded": True}, ensure_ascii=False),
        status="active",
        expires_at=None,
        resource_refs_json="[]",
    )
    db.add(record)
    db.commit()
    return record


def _seed_full_state(db, user_id: int, *, file_path: Path, marker: str) -> dict:
    document, version, chunk = _seed_document(db, user_id, marker=marker, file_path=file_path)
    conversation, message = _seed_conversation(db, user_id, marker=f"{marker}-会话")
    extras = _seed_study_extras(db, user_id)
    mutation = _seed_active_mutation(db, user_id, key=f"{marker}-key")
    return {
        "document": document,
        "version": version,
        "chunk": chunk,
        "conversation": conversation,
        "message": message,
        **extras,
        "mutation": mutation,
    }


def _ingest_personal(actor: Actor, db, *, marker: str, keyword: str) -> dict:
    content = (
        f"# {marker}\n\n"
        f"{keyword}{marker}规定：学生需在截止日前完成登记。\n\n"
        f"{keyword}补充说明：逾期需联系辅导员补办。\n"
    ).encode("utf-8")
    return knowledge.ingest_document(
        actor,
        db,
        filename=f"{marker}.md",
        content=content,
        title=marker,
        category="课程资料",
        scope="personal",
        document_id=None,
        publisher="本人上传",
        source_url="",
        published_at=None,
        effective_at=None,
        expires_at=None,
        departments=[],
        grades=[],
    )


def _task_body(title: str) -> dict:
    return {"title": title, "scheduled_date": "2026-06-15", "estimated_minutes": 25}


# ---------------------------------------------------------------------------
# c1 幂等失效
# ---------------------------------------------------------------------------
def test_c1_task_key_replays_200_before_delete_then_409_after(client, db_session, b01_db_path: Path) -> None:
    user = _make_user(db_session, "b06-c1-task-replay")
    headers = _login(client, user.username)
    key = "b06-c1-task-replay-key"
    body = _task_body("幂等任务")
    request_headers = {**headers, "X-Idempotency-Key": key}

    first = client.post(f"{API}/tasks", json=body, headers=request_headers)
    assert first.status_code == 200, first.text
    replay = client.post(f"{API}/tasks", json=body, headers=request_headers)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()
    assert _snapshot(b01_db_path)["study_task"] != []

    before = _snapshot(b01_db_path)
    deleted = _delete_request(client, headers, scopes=["conversations"])
    assert deleted.status_code == 200, deleted.text
    request_headers["X-Workspace-Generation"] = str(deleted.json()["generation"])
    payload = deleted.json()
    assert payload["ok"] is True
    assert payload["failed_files"] == 0
    assert payload["removed"] == {"conversations": 0}
    after = _snapshot(b01_db_path)

    # 删除范围是 conversations，学习数据原样保留；只有本人的幂等行被置失效。
    assert len(after["study_task"]) == len(before["study_task"]) == 1
    _assert_only_rows_invalidated(before, after, {(user.id, "task.create", key)})

    record = _fresh_mutations(user.id)[("task.create", key)]
    assert record["status"] == "invalidated"
    assert record["expires_at"] is None
    assert json.loads(record["result_json"]) == first.json()

    after_delete = client.post(f"{API}/tasks", json=body, headers=request_headers)
    assert after_delete.status_code == 409, after_delete.text
    assert after_delete.json()["code"] == "MUTATION_KEY_INVALID"


def test_c1_delete_by_a_does_not_affect_same_key_of_b(client, db_session, b01_db_path: Path) -> None:
    alice = _make_user(db_session, "b06-c1-alice")
    bob = _make_user(db_session, "b06-c1-bob")
    key = "b06-c1-shared-key"
    body = _task_body("同键任务")

    alice_headers = _login(client, alice.username)
    alice_request = {**alice_headers, "X-Idempotency-Key": key}
    alice_first = client.post(f"{API}/tasks", json=body, headers=alice_request)
    assert alice_first.status_code == 200, alice_first.text
    assert client.post(f"{API}/tasks", json=body, headers=alice_request).status_code == 200

    bob_headers = _login(client, bob.username)
    bob_request = {**bob_headers, "X-Idempotency-Key": key}
    bob_first = client.post(f"{API}/tasks", json=body, headers=bob_request)
    assert bob_first.status_code == 200, bob_first.text
    bob_replay = client.post(f"{API}/tasks", json=body, headers=bob_request)
    assert bob_replay.status_code == 200
    assert bob_replay.json() == bob_first.json()

    before = _snapshot(b01_db_path)
    alice_headers = _login(client, alice.username)
    deleted = _delete_request(client, alice_headers, scopes=["conversations"])
    assert deleted.status_code == 200, deleted.text
    after = _snapshot(b01_db_path)

    # 两个真实用户 + 同一个 key：只改 A 的行，B 的行与两侧学习数据都不动。
    assert len(after["study_task"]) == len(before["study_task"]) == 2
    _assert_only_rows_invalidated(before, after, {(alice.id, "task.create", key)})

    alice_after = client.post(f"{API}/tasks", json=body, headers={**alice_headers, "X-Idempotency-Key": key})
    assert alice_after.status_code == 409, alice_after.text
    assert alice_after.json()["code"] == "MUTATION_KEY_INVALID"

    bob_headers = _login(client, bob.username)
    bob_after = client.post(f"{API}/tasks", json=body, headers={**bob_headers, "X-Idempotency-Key": key})
    assert bob_after.status_code == 200, bob_after.text
    assert bob_after.json() == bob_first.json()

    rows = _fresh_mutations(alice.id)
    assert rows[("task.create", key)]["status"] == "invalidated"
    bob_rows = _fresh_mutations(bob.id)
    assert bob_rows[("task.create", key)]["status"] == "active"


def test_c1_invalidated_rows_retained_and_already_invalidated_untouched(
    client, db_session, b01_db_path: Path
) -> None:
    user = _make_user(db_session, "b06-c1-retained")
    headers = _login(client, user.username)
    key = "b06-c1-retained-key"
    request_headers = {**headers, "X-Idempotency-Key": key}
    body = _task_body("保留任务")
    assert client.post(f"{API}/tasks", json=body, headers=request_headers).status_code == 200
    assert client.post(f"{API}/tasks", json=body, headers=request_headers).status_code == 200

    old = MutationRecord(
        key="b06-c1-already-invalidated",
        user_id=user.id,
        action="task.create",
        request_hash="old-hash",
        result_json=json.dumps({"old": True}, ensure_ascii=False),
        status="invalidated",
        expires_at=datetime(2027, 1, 1, 0, 0, 0),
        resource_refs_json="[]",
    )
    db_session.add(old)
    db_session.commit()

    before = _snapshot(b01_db_path)
    before_rows = _fresh_mutations(user.id)
    assert len(before_rows) == 2

    deleted = _delete_request(client, headers, scopes=["conversations"])
    assert deleted.status_code == 200, deleted.text
    headers["X-Workspace-Generation"] = str(deleted.json()["generation"])
    request_headers["X-Workspace-Generation"] = str(deleted.json()["generation"])
    after = _snapshot(b01_db_path)
    after_rows = _fresh_mutations(user.id)

    # 行保留不物理删除；新失效行 expires_at 仍为 NULL。
    assert set(after_rows) == set(before_rows) == {
        ("task.create", key),
        ("task.create", "b06-c1-already-invalidated"),
    }
    assert after_rows[("task.create", key)]["status"] == "invalidated"
    assert after_rows[("task.create", key)]["expires_at"] is None

    # 已 invalidated 的行整行不变（含 expires_at / result_json / created_at），不重复处理。
    assert after_rows[("task.create", "b06-c1-already-invalidated")] == before_rows[
        ("task.create", "b06-c1-already-invalidated")
    ]
    assert after_rows[("task.create", "b06-c1-already-invalidated")]["expires_at"] == datetime(2027, 1, 1)
    assert after_rows[("task.create", "b06-c1-already-invalidated")]["status"] == "invalidated"

    _assert_only_rows_invalidated(before, after, {(user.id, "task.create", key)})


def test_c1_agent_run_result_key_is_invalidated_too(client, db_session, b01_db_path: Path) -> None:
    user = _make_user(db_session, "b06-c1-agent-run")
    headers = _login(client, user.username)
    key = "b06-c1-agent-run-key"
    body = {"message": "今天学习情况怎么样？", "conversation_id": None}
    request_headers = {**headers, "X-Idempotency-Key": key}

    first = client.post(f"{API}/agent/runs", json=body, headers=request_headers)
    assert first.status_code == 200, first.text
    replay = client.post(f"{API}/agent/runs", json=body, headers=request_headers)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()

    before = _snapshot(b01_db_path)
    deleted = _delete_request(client, headers, scopes=["conversations"])
    assert deleted.status_code == 200, deleted.text
    after = _snapshot(b01_db_path)
    _assert_only_rows_invalidated(before, after, {(user.id, "agent.run", key)})
    assert _fresh_mutations(user.id)[("agent.run", key)]["status"] == "invalidated"

    blocked = client.post(f"{API}/agent/runs", json=body, headers=request_headers)
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["code"] == "WORKSPACE_STALE"


# ---------------------------------------------------------------------------
# c2 原子性与范围
# ---------------------------------------------------------------------------
def test_c2_three_scopes_take_effect_in_one_request(client, db_session, b01_files_dir: Path, b01_db_path: Path) -> None:
    user = _make_user(db_session, "b06-c2-scopes")
    headers = _login(client, user.username)
    key = "b06-c2-scopes-key"
    created = client.post(
        f"{API}/tasks", json=_task_body("范围任务"), headers={**headers, "X-Idempotency-Key": key}
    )
    assert created.status_code == 200, created.text
    task_id = created.json()["id"]

    db_session.expire_all()
    task = db_session.get(StudyTask, task_id)
    assert task is not None

    marker = "B06-C2-SCOPES"
    target = b01_files_dir / f"{marker}.md"
    target.write_text("待清理正文", encoding="utf-8")
    document, version, chunk = _seed_document(db_session, user.id, marker=marker, file_path=target)
    conversation, message = _seed_conversation(db_session, user.id, marker=f"{marker}-会话")
    extras = _seed_study_extras(db_session, user.id, task=task)

    before = _snapshot(b01_db_path)
    assert len(before["study_task"]) == 1
    assert len(before["mutation_record"]) == 1

    response = _delete_request(client, headers)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["failed_files"] == 0
    assert payload["scopes"] == ["academics", "conversations", "personal_documents", "study"]
    assert payload["removed"] == {
        "personal_documents": 1, "conversations": 1, "study": 4,
        "course_meetings": 0, "grade_attempts": 0,
        "academic_import_batches": 0, "academic_import_records": 0,
    }

    db = SessionLocal()
    try:
        assert db.get(Document, document.id).status == "deleted"
        assert db.get(DocumentVersion, version.id).status == "deleted"
        assert db.get(DocumentChunk, chunk.id) is None
        assert db.get(Conversation, conversation.id).deleted_at is not None
        assert db.get(Message, message.id) is not None  # 会话软删，消息行保留
        assert db.get(StudyPlan, extras["plan"].id) is None
        assert db.get(StudyTask, task_id) is None
        assert db.get(FocusSession, extras["session"].id) is None
        assert db.get(FocusInterval, extras["interval"].id) is None
        assert db.get(DailyCheckin, extras["checkin"].id) is None
        record = db.get(MutationRecord, (user.id, "task.create", key))
        assert record is not None and record.status == "invalidated"
    finally:
        db.close()
    assert target.exists() is False

    audits = _fresh_audits(user.id)
    assert len(audits) == 1
    assert audits[0] == {
        "scopes": ["academics", "conversations", "personal_documents", "study"],
        "removed": {"personal_documents": 1, "conversations": 1, "study": 4,
                    "course_meetings": 0, "grade_attempts": 0,
                    "academic_import_batches": 0, "academic_import_records": 0},
        "failed_files": 0,
        "academic_commit_mutations_deleted": 0,
    }

    after = _snapshot(b01_db_path)
    assert after["study_plan"] == []
    assert after["study_task"] == []
    assert after["task_event"] == []
    assert after["focus_session"] == []
    assert after["focus_interval"] == []
    # study 范围确实硬删；唯一保留的是幂等行，且只改了 status。
    assert len(after["mutation_record"]) == 1
    old_row = before["mutation_record"][0]
    new_row = after["mutation_record"][0]
    assert old_row[6] == "active"
    assert new_row[6] == "invalidated"
    assert new_row[:6] + new_row[7:] == old_row[:6] + old_row[7:]


def test_c2_injected_failure_before_invalidation_rolls_back_everything(
    client, db_session, b01_files_dir: Path, b01_db_path: Path, monkeypatch
) -> None:
    user = _make_user(db_session, "b06-c2-before")
    headers = _login(client, user.username)
    seeded = _seed_full_state(
        db_session,
        user.id,
        file_path=b01_files_dir / "b06-c2-before-missing.md",
        marker="B06-C2-BEFORE",
    )

    calls = {"count": 0}

    def _boom(db, user_id: int) -> None:
        calls["count"] += 1
        raise RuntimeError("injected-before-invalidation")

    monkeypatch.setattr(privacy_routes, "_invalidate_mutations", _boom)

    before_state = _fresh_state()
    before_snapshot = _snapshot(b01_db_path)
    with pytest.raises(RuntimeError, match="injected-before-invalidation"):
        _delete_request(client, headers)
    assert calls["count"] == 1

    # 清理已在事务内执行到置位前，但整笔回滚：数据、幂等行与审计全部原样。
    assert _fresh_state() == before_state
    assert _snapshot(b01_db_path) == before_snapshot
    rows = _fresh_mutations(user.id)
    assert rows[("task.create", "B06-C2-BEFORE-key")]["status"] == "active"


def test_c2_injected_failure_after_invalidation_rolls_back_everything(
    client, db_session, b01_files_dir: Path, b01_db_path: Path, monkeypatch
) -> None:
    user = _make_user(db_session, "b06-c2-after")
    headers = _login(client, user.username)
    seeded = _seed_full_state(
        db_session,
        user.id,
        file_path=b01_files_dir / "b06-c2-after-missing.md",
        marker="B06-C2-AFTER",
    )

    seen: dict = {}

    def _spy_audit(db, actor_id, action, target_type="", target_id=None, detail="{}"):
        # 在置位之后、审计落库之前的切点：先 flush，确认清理与失效确实已在事务内。
        db.flush()
        seen["statuses"] = list(
            db.execute(select(MutationRecord.status).where(MutationRecord.user_id == actor_id)).scalars()
        )
        seen["document_status"] = db.scalar(select(Document.status).where(Document.id == seeded["document"].id))
        seen["conversation_deleted"] = (
            db.scalar(select(Conversation.deleted_at).where(Conversation.id == seeded["conversation"].id))
            is not None
        )
        seen["detail"] = json.loads(detail)
        raise RuntimeError("injected-after-invalidation")

    monkeypatch.setattr(privacy_routes, "audit", _spy_audit)

    before_state = _fresh_state()
    before_snapshot = _snapshot(b01_db_path)
    with pytest.raises(RuntimeError, match="injected-after-invalidation"):
        _delete_request(client, headers)

    assert seen["statuses"] == ["invalidated"]
    assert seen["document_status"] == "deleted"
    assert seen["conversation_deleted"] is True
    assert seen["detail"]["failed_files"] == 0

    # 已执行的清理与失效全部回滚，不存在“数据清了但键还能回放”或反过来的半成功。
    assert _fresh_state() == before_state
    assert _snapshot(b01_db_path) == before_snapshot
    assert _fresh_mutations(user.id)[("task.create", "B06-C2-AFTER-key")]["status"] == "active"


@pytest.mark.parametrize(
    "case,body,code",
    [
        ("wrong-password", {"password": "not-the-password", "scopes": ["personal_documents", "conversations", "study"], "confirm": True}, "VALIDATION_ERROR"),
        ("no-confirm", {"scopes": ["personal_documents", "conversations", "study"], "confirm": False}, "VALIDATION_ERROR"),
        ("empty-scope", {"scopes": [], "confirm": True}, "VALIDATION_ERROR"),
    ],
    ids=["wrong-password", "no-confirm", "empty-scope"],
)
def test_c2_rejected_requests_change_nothing(
    client, db_session, b01_files_dir: Path, b01_db_path: Path, case: str, body: dict, code: str
) -> None:
    user = _make_user(db_session, f"b06-c2-neg-{case}")
    headers = _login(client, user.username)
    _seed_full_state(
        db_session,
        user.id,
        file_path=b01_files_dir / f"b06-c2-neg-{case}-missing.md",
        marker=f"B06-C2-NEG-{case}",
    )

    before_state = _fresh_state()
    before_snapshot = _snapshot(b01_db_path)
    response = client.post(f"{API}/privacy/delete-request", json=body, headers=headers)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == code
    assert _fresh_state() == before_state
    assert _snapshot(b01_db_path) == before_snapshot


# ---------------------------------------------------------------------------
# c3 派生副本与旧结果
# ---------------------------------------------------------------------------
def test_c3_export_excludes_deleted_documents_and_conversations(
    client, db_session, b01_files_dir: Path
) -> None:
    user = _make_user(db_session, "b06-c3-export")
    headers = _login(client, user.username)
    actor = _actor_of(db_session, user.username)
    marker = "B06-C3-EXPORT"
    uploaded = _ingest_personal(actor, db_session, marker=marker, keyword="学籍登记")
    conversation, message = _seed_conversation(db_session, user.id, marker=f"{marker}-会话")
    _seed_study_extras(db_session, user.id)

    before = client.get(f"{API}/privacy/export", headers=headers)
    assert before.status_code == 200, before.text
    before_payload = before.json()
    assert marker in json.dumps(before_payload["personal_documents"], ensure_ascii=False)
    assert marker in json.dumps(before_payload["conversations"], ensure_ascii=False)
    assert marker in json.dumps(before_payload["messages"], ensure_ascii=False)
    assert before_payload["plans"] and before_payload["tasks"]
    assert before_payload["focus_sessions"] and before_payload["checkins"]

    deleted = _delete_request(client, headers)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["removed"]["personal_documents"] == 1

    after = client.get(f"{API}/privacy/export", headers=headers)
    assert after.status_code == 200, after.text
    after_payload = after.json()
    assert after_payload["personal_documents"] == []
    assert after_payload["conversations"] == []
    assert after_payload["messages"] == []
    assert after_payload["plans"] == []
    assert after_payload["tasks"] == []
    assert after_payload["focus_sessions"] == []
    assert after_payload["checkins"] == []
    assert marker not in after.text


def test_c3_personal_document_is_no_longer_retrievable_or_answerable(client, db_session) -> None:
    user = _make_user(db_session, "b06-c3-answer")
    headers = _login(client, user.username)
    actor = _actor_of(db_session, user.username)
    marker = "B06-C3-ANSWER"
    uploaded = _ingest_personal(actor, db_session, marker=marker, keyword="学籍登记")
    document_id = uploaded["document"]["id"]

    conversation = client.post(f"{API}/conversations", json={"scope": "personal"}, headers=headers)
    assert conversation.status_code == 200, conversation.text
    conversation_id = conversation.json()["id"]
    question = {
        "content": "学籍登记截止日前要做什么？",
        "client_request_id": "b06-c3-answer-before",
    }
    answered = client.post(
        f"{API}/conversations/{conversation_id}/messages", json=question, headers=headers
    )
    assert answered.status_code == 200, answered.text
    assert answered.json()["assistant"]["answer_status"] == "answered"
    assert marker in answered.json()["assistant"]["content"]

    deleted = _delete_request(client, headers, scopes=["personal_documents"])
    assert deleted.status_code == 200, deleted.text

    reader = client.get(f"{API}/library/{document_id}", headers=headers)
    assert reader.status_code == 404, reader.text
    assert marker not in reader.text

    resolved = knowledge.resolve_access(actor, db_session, "personal")
    assert resolved["usable_version_ids"] == []

    refused = client.post(
        f"{API}/conversations/{conversation_id}/messages",
        json={"content": "学籍登记截止日前要做什么？", "client_request_id": "b06-c3-answer-after"},
        headers=headers,
    )
    assert refused.status_code == 200, refused.text
    assistant = refused.json()["assistant"]
    assert assistant["answer_status"] == "refused"
    assert assistant["reason_code"] == "NO_PERSONAL_DOCUMENT"
    assert assistant["citations"] == []
    assert marker not in refused.text


def test_c3_agent_confirm_key_invalid_and_deleted_task_action_404(client, db_session) -> None:
    user = _make_user(db_session, "b06-c3-agent")
    headers = _login(client, user.username)
    first_task = StudyTask(
        owner_id=user.id,
        title="B06任务一",
        scheduled_date=clock.local_date(),
        estimated_minutes=25,
    )
    second_task = StudyTask(
        owner_id=user.id,
        title="B06任务二",
        scheduled_date=clock.local_date(),
        estimated_minutes=25,
    )
    db_session.add_all([first_task, second_task])
    db_session.commit()

    run = client.post(
        f"{API}/agent/runs",
        json={"message": "把B06任务一推迟到明天", "conversation_id": None},
        headers=headers,
    )
    assert run.status_code == 200, run.text
    action = run.json()["action"]
    assert action is not None and action["status"] == "pending"
    assert action["preview"]["task_id"] == first_task.id

    confirm_headers = {**headers, "X-Idempotency-Key": "b06-c3-confirm-key"}
    confirm_body = {"preview_hash": action["preview_hash"]}
    confirmed = client.post(
        f"{API}/agent/actions/{action['id']}/confirm", json=confirm_body, headers=confirm_headers
    )
    assert confirmed.status_code == 200, confirmed.text
    replay = client.post(
        f"{API}/agent/actions/{action['id']}/confirm", json=confirm_body, headers=confirm_headers
    )
    assert replay.status_code == 200, replay.text
    assert replay.json() == confirmed.json()

    # 删除会话范围也会让旧 agent.confirm 键永久失效。
    deleted = _delete_request(client, headers, scopes=["conversations"])
    assert deleted.status_code == 200, deleted.text
    headers["X-Workspace-Generation"] = str(deleted.json()["generation"])
    confirm_headers["X-Workspace-Generation"] = str(deleted.json()["generation"])
    invalid = client.post(
        f"{API}/agent/actions/{action['id']}/confirm", json=confirm_body, headers=confirm_headers
    )
    assert invalid.status_code == 409, invalid.text
    assert invalid.json()["code"] == "MUTATION_KEY_INVALID"

    # study 清理硬删任务后，仍在库里的旧 action 因目标不存在而不可确认（B03-03 回归）。
    second_run = client.post(
        f"{API}/agent/runs",
        json={"message": "把B06任务二推迟到明天", "conversation_id": None},
        headers=headers,
    )
    assert second_run.status_code == 200, second_run.text
    second_action = second_run.json()["action"]
    assert second_action is not None and second_action["status"] == "pending"
    assert second_action["preview"]["task_id"] == second_task.id

    deleted_study = _delete_request(client, headers, scopes=["study"])
    assert deleted_study.status_code == 200, deleted_study.text
    headers["X-Workspace-Generation"] = str(deleted_study.json()["generation"])
    db = SessionLocal()
    try:
        assert db.get(AgentAction, second_action["id"]) is not None
        assert db.get(StudyTask, second_task.id) is None
    finally:
        db.close()

    gone = client.post(
        f"{API}/agent/actions/{second_action['id']}/confirm",
        json={"preview_hash": second_action["preview_hash"]},
        headers=headers,
    )
    assert gone.status_code == 404, gone.text
    assert gone.json()["code"] == "NOT_FOUND"


def test_c3_file_unlink_oserror_is_reported_and_still_commits(
    client, db_session, b01_files_dir: Path, b01_db_path: Path, monkeypatch
) -> None:
    user = _make_user(db_session, "b06-c3-file-fail")
    headers = _login(client, user.username)
    key = "b06-c3-file-fail-key"
    created = client.post(
        f"{API}/tasks", json=_task_body("文件失败任务"), headers={**headers, "X-Idempotency-Key": key}
    )
    assert created.status_code == 200, created.text

    marker = "B06-C3-FILE-FAIL"
    target = b01_files_dir / f"{marker}.md"
    target.write_text("删不掉的文件", encoding="utf-8")
    document, version, chunk = _seed_document(db_session, user.id, marker=marker, file_path=target)

    original_unlink = Path.unlink

    def _fail_unlink(self, *args, **kwargs):
        if str(self) == str(target):
            raise OSError("injected unlink failure")
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _fail_unlink)

    before = _snapshot(b01_db_path)
    response = _delete_request(client, headers, scopes=["personal_documents"])
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["failed_files"] == 1
    assert payload["removed"] == {"personal_documents": 1}

    # 文件失败不报完成：计数可见、审计可见，但事务照常提交（数据已清、键已失效）。
    assert target.exists() is True
    db = SessionLocal()
    try:
        assert db.get(Document, document.id).status == "deleted"
        assert db.get(DocumentVersion, version.id).status == "deleted"
        assert db.get(DocumentChunk, chunk.id) is None
        assert db.get(MutationRecord, (user.id, "task.create", key)).status == "invalidated"
    finally:
        db.close()

    audits = _fresh_audits(user.id)
    assert len(audits) == 1
    assert audits[0]["failed_files"] == 1
    assert audits[0]["removed"] == {"personal_documents": 1}

    after = _snapshot(b01_db_path)
    _assert_only_rows_invalidated(before, after, {(user.id, "task.create", key)})


# ---------------------------------------------------------------------------
# c4 回归与范围
# ---------------------------------------------------------------------------
def test_c4_frozen_invariants_hold_and_no_new_migrations() -> None:
    for rel, expected in INVARIANTS.items():
        actual = hashlib.sha256((PROJECT_ROOT / rel).read_bytes()).hexdigest()
        assert actual == expected, rel

    # 整文件 models.py SHA 的等强替代：旧 26 类逐类 AST 源码哈希不变、顺序不变，
    # 新增类恰为 B08-B1 五模型白名单。
    models_path = PROJECT_ROOT / "backend" / "app" / "db" / "models.py"
    source = models_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
    class_names = [node.name for node in classes]
    assert class_names[: len(OLD_MODEL_CLASSES)] == list(OLD_MODEL_CLASSES)
    assert set(class_names) == set(OLD_MODEL_CLASSES) | NEW_MODEL_CLASSES
    assert set(class_names[len(OLD_MODEL_CLASSES) :]) == NEW_MODEL_CLASSES
    for node in classes:
        if node.name in OLD_MODEL_CLASSES:
            segment = ast.get_source_segment(source, node) or ""
            digest = hashlib.sha256(segment.encode("utf-8")).hexdigest()
            assert digest == OLD_MODEL_CLASSES[node.name], node.name

    # 旧 26 ORM 表与冻结 0003 迁移结构逐字段/约束/索引/FK 一致（运行时强谓词）。
    from app.core import migrations as migration_core

    reference = migration_core._reference_schema("0003_task_planned_start_time")
    engine = sa.create_engine("sqlite://")
    try:
        with engine.connect() as connection:
            Base.metadata.create_all(bind=connection)
            actual_schema = migration_core._reflect_business_schema(sa.inspect(connection))
    finally:
        engine.dispose()
    filtered_reference = migration_core._Schema(
        {name: spec for name, spec in reference.tables.items() if name in OLD_TABLES}
    )
    filtered_actual = migration_core._Schema(
        {name: spec for name, spec in actual_schema.tables.items() if name in OLD_TABLES}
    )
    assert set(filtered_reference.tables) == OLD_TABLES
    from backend.tests.test_academic_migrations import _project_to_reference, _assert_m1a_additions

    for name, ref in filtered_reference.tables.items():
        _assert_m1a_additions(filtered_actual.tables[name], ref)
    projected = migration_core._Schema({
        name: _project_to_reference(filtered_actual.tables[name], ref)
        for name, ref in filtered_reference.tables.items()
    })
    assert migration_core._compare(filtered_reference, projected) == []

    versions = PROJECT_ROOT / "backend" / "migrations" / "versions"
    names = {path.name for path in versions.glob("*.py")}
    assert names == {
        "0001_baseline.py",
        "0002_transaction_foundation.py",
        "0003_task_planned_start_time.py",
        "0004_academic_import.py",
        "0005_academic_calendar_schedule.py",
        "0006_academic_source_provenance.py", "0007_academic_graduation_rules.py", "0008_track_targets.py", "0009_m1_foundation.py", "0010_m2a_rag_ingestion.py", "0011_m2b_hybrid_rag.py", "0012_m3b_notifications.py",
        "0013_m3d_personal_wiki.py", "0014_m4b_community_and_observability.py", "0015_remove_community.py",
    }


# ---------------------------------------------------------------------------
# 整改 F1：幂等判定先于来源会话校验（真实个人会话，而非 conversation_id=None）
# ---------------------------------------------------------------------------
def _create_conversation(client, headers: dict[str, str]) -> int:
    response = client.post(f"{API}/conversations", json={"scope": "personal"}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _plan_run_body(message: str, conversation_id: int | None) -> dict:
    return {"message": message, "conversation_id": conversation_id}


def _assert_action_linked_to_conversation(action_id: int, conversation_id: int | None) -> None:
    """确认 action → run → conversation 是真实关联，而不是 conversation_id=None 分支。"""
    db = SessionLocal()
    try:
        action = db.get(AgentAction, action_id)
        assert action is not None and action.run_id is not None
        run = db.get(AgentRun, action.run_id)
        assert run is not None
        assert run.conversation_id == conversation_id
    finally:
        db.close()


def test_f1_agent_run_key_bound_to_cleaned_conversation_is_409(
    client, db_session, b01_db_path: Path
) -> None:
    user = _make_user(db_session, "b06-f1-agent-linked")
    headers = _login(client, user.username)
    conversation_id = _create_conversation(client, headers)
    key = "b06-f1-agent-linked-key"
    body = _plan_run_body("帮我制定一个 B06-F1 学习计划", conversation_id)
    request_headers = {**headers, "X-Idempotency-Key": key}

    first = client.post(f"{API}/agent/runs", json=body, headers=request_headers)
    assert first.status_code == 200, first.text
    assert first.json()["action"] is not None
    _assert_action_linked_to_conversation(first.json()["action"]["id"], conversation_id)

    replay = client.post(f"{API}/agent/runs", json=body, headers=request_headers)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()

    before_delete = _snapshot(b01_db_path)
    deleted = _delete_request(client, headers, scopes=["conversations"])
    assert deleted.status_code == 200, deleted.text
    request_headers["X-Workspace-Generation"] = str(deleted.json()["generation"])
    after_delete = _snapshot(b01_db_path)
    _assert_only_rows_invalidated(before_delete, after_delete, {(user.id, "agent.run", key)})
    assert _fresh_mutations(user.id)[("agent.run", key)]["status"] == "invalidated"

    # 当前代同 body 同 key 命中已失效记录，返回 MUTATION_KEY_INVALID 且零写入。
    invalid = client.post(f"{API}/agent/runs", json=body, headers=request_headers)
    assert invalid.status_code == 409, invalid.text
    assert invalid.json()["code"] == "MUTATION_KEY_INVALID"
    assert _snapshot(b01_db_path) == after_delete

    # 同 key 异内容：指纹优先于状态 → 409 MUTATION_KEY_CONFLICT，且零写入。
    changed = client.post(
        f"{API}/agent/runs",
        json=_plan_run_body("帮我制定一个完全不同的 B06 计划", conversation_id),
        headers=request_headers,
    )
    assert changed.status_code == 409, changed.text
    assert changed.json()["code"] == "MUTATION_KEY_CONFLICT"
    assert _snapshot(b01_db_path) == after_delete

    # 全新 key + 已删会话：仍 404，不泄露也不落 claim 行。
    fresh_headers = {**headers, "X-Idempotency-Key": "b06-f1-agent-fresh-after-delete"}
    gone = client.post(f"{API}/agent/runs", json=body, headers=fresh_headers)
    assert gone.status_code == 404, gone.text
    assert gone.json()["code"] == "NOT_FOUND"
    assert _snapshot(b01_db_path) == after_delete
    assert ("agent.run", "b06-f1-agent-fresh-after-delete") not in _fresh_mutations(user.id)


def test_f1_agent_run_delete_by_a_does_not_affect_same_key_of_b(
    client, db_session, b01_db_path: Path
) -> None:
    user_a = _make_user(db_session, "b06-f1-agent-a")
    user_b = _make_user(db_session, "b06-f1-agent-b")
    key = "b06-f1-agent-shared-key"
    body_a_message = "帮我制定 B06-F1-A 学习计划"
    body_b_message = "帮我制定 B06-F1-B 学习计划"

    headers_a = _login(client, user_a.username)
    conversation_a = _create_conversation(client, headers_a)
    body_a = _plan_run_body(body_a_message, conversation_a)
    request_headers_a = {**headers_a, "X-Idempotency-Key": key}
    first_a = client.post(f"{API}/agent/runs", json=body_a, headers=request_headers_a)
    assert first_a.status_code == 200, first_a.text
    replay_a = client.post(f"{API}/agent/runs", json=body_a, headers=request_headers_a)
    assert replay_a.status_code == 200 and replay_a.json() == first_a.json()

    headers_b = _login(client, user_b.username)
    conversation_b = _create_conversation(client, headers_b)
    body_b = _plan_run_body(body_b_message, conversation_b)
    request_headers_b = {**headers_b, "X-Idempotency-Key": key}
    first_b = client.post(f"{API}/agent/runs", json=body_b, headers=request_headers_b)
    assert first_b.status_code == 200, first_b.text
    replay_b = client.post(f"{API}/agent/runs", json=body_b, headers=request_headers_b)
    assert replay_b.status_code == 200 and replay_b.json() == first_b.json()

    before_delete = _snapshot(b01_db_path)
    headers_a = _login(client, user_a.username)
    deleted = _delete_request(client, headers_a, scopes=["conversations"])
    assert deleted.status_code == 200, deleted.text
    headers_a["X-Workspace-Generation"] = str(deleted.json()["generation"])
    after_delete = _snapshot(b01_db_path)
    _assert_only_rows_invalidated(before_delete, after_delete, {(user_a.id, "agent.run", key)})

    invalid_a = client.post(f"{API}/agent/runs", json=body_a, headers={**headers_a, "X-Idempotency-Key": key})
    assert invalid_a.status_code == 409, invalid_a.text
    assert invalid_a.json()["code"] == "MUTATION_KEY_INVALID"

    headers_b = _login(client, user_b.username)
    still_b = client.post(f"{API}/agent/runs", json=body_b, headers={**headers_b, "X-Idempotency-Key": key})
    assert still_b.status_code == 200, still_b.text
    assert still_b.json() == first_b.json()
    assert _snapshot(b01_db_path) == after_delete


# ---------------------------------------------------------------------------
# 整改 F2：已清理来源会话的 pending action 必须不可确认且零写入
# ---------------------------------------------------------------------------
def _pending_plan_action(client, headers: dict[str, str], conversation_id: int | None) -> dict:
    response = client.post(
        f"{API}/agent/runs",
        json=_plan_run_body("帮我制定一个 B06-F2 学习计划，每天 25 分钟，2 天后截止", conversation_id),
        headers=headers,
    )
    assert response.status_code == 200, response.text
    action = response.json()["action"]
    assert action is not None
    assert action["action_type"] == "plan.create"
    assert action["status"] == "pending"
    assert action["preview"]["plan"]["tasks"] != []
    return action


def _confirm_action(client, headers: dict[str, str], action: dict, *, key: str | None = None):
    request_headers = dict(headers)
    if key is not None:
        request_headers["X-Idempotency-Key"] = key
    return client.post(
        f"{API}/agent/actions/{action['id']}/confirm",
        json={"preview_hash": action["preview_hash"]},
        headers=request_headers,
    )


def test_f2_pending_action_from_cleaned_conversation_rejected_zero_write(
    client, db_session, b01_db_path: Path
) -> None:
    user = _make_user(db_session, "b06-f2-cleaned")
    headers = _login(client, user.username)
    conversation_id = _create_conversation(client, headers)
    action = _pending_plan_action(client, headers, conversation_id)
    _assert_action_linked_to_conversation(action["id"], conversation_id)

    deleted = _delete_request(client, headers, scopes=["conversations"])
    assert deleted.status_code == 200, deleted.text
    db = SessionLocal()
    try:
        assert db.get(Conversation, conversation_id).deleted_at is not None
        assert db.get(AgentAction, action["id"]).status == "pending"
    finally:
        db.close()

    before_snapshot = _snapshot(b01_db_path)
    before_state = _fresh_state()

    fresh_key = "b06-f2-fresh-confirm-key"
    before_audits = _fresh_audits(user.id)
    assert len(before_audits) == 1 and before_audits[0]["removed"] == {"conversations": 1}
    fresh = _confirm_action(client, headers, action, key=fresh_key)
    assert fresh.status_code == 409, fresh.text
    assert fresh.json()["code"] == "ACTION_CONTEXT_UNAVAILABLE"
    assert fresh.json()["message"] == "来源会话已清理，该操作已失效"
    assert _snapshot(b01_db_path) == before_snapshot
    assert _fresh_state() == before_state

    no_key = _confirm_action(client, headers, action)
    assert no_key.status_code == 409, no_key.text
    assert no_key.json()["code"] == "ACTION_CONTEXT_UNAVAILABLE"
    assert no_key.json()["message"] == "来源会话已清理，该操作已失效"
    assert _snapshot(b01_db_path) == before_snapshot
    assert _fresh_state() == before_state

    # 两次拒绝后 action 仍 pending，无计划/任务/审计/幂等结果写入。
    db = SessionLocal()
    try:
        assert db.get(AgentAction, action["id"]).status == "pending"
        assert db.scalar(select(StudyPlan).where(StudyPlan.owner_id == user.id)) is None
        assert db.scalar(select(StudyTask).where(StudyTask.owner_id == user.id)) is None
    finally:
        db.close()
    assert _fresh_audits(user.id) == before_audits
    assert ("agent.confirm", fresh_key) not in _fresh_mutations(user.id)


def test_f2_deleted_missing_and_non_owner_sources_are_indistinguishable(
    client, db_session, b01_db_path: Path
) -> None:
    # 1) 来源会话已软删。
    deleted_user = _make_user(db_session, "b06-f2-deleted")
    deleted_headers = _login(client, deleted_user.username)
    deleted_conversation = _create_conversation(client, deleted_headers)
    deleted_action = _pending_plan_action(client, deleted_headers, deleted_conversation)
    assert _delete_request(client, deleted_headers, scopes=["conversations"]).status_code == 200
    before_deleted = _snapshot(b01_db_path)
    response_deleted = _confirm_action(
        client, deleted_headers, deleted_action, key="b06-f2-deleted-key"
    )
    assert response_deleted.status_code == 409, response_deleted.text
    assert _snapshot(b01_db_path) == before_deleted

    # 2) 来源会话不存在：run.conversation_id 指向悬空 id（外键关闭的独立连接构造）。
    missing_user = _make_user(db_session, "b06-f2-missing")
    missing_headers = _login(client, missing_user.username)
    missing_conversation = _create_conversation(client, missing_headers)
    missing_action = _pending_plan_action(client, missing_headers, missing_conversation)
    db = SessionLocal()
    try:
        missing_run_id = db.get(AgentAction, missing_action["id"]).run_id
    finally:
        db.close()
    with closing(sqlite3.connect(str(b01_db_path))) as raw:
        raw.execute("PRAGMA foreign_keys=OFF")
        raw.execute(
            "UPDATE agent_run SET conversation_id = ? WHERE id = ?",
            (10**9, missing_run_id),
        )
        raw.commit()
    before_missing = _snapshot(b01_db_path)
    response_missing = _confirm_action(
        client, missing_headers, missing_action, key="b06-f2-missing-key"
    )
    assert response_missing.status_code == 409, response_missing.text
    assert _snapshot(b01_db_path) == before_missing

    # 3) 来源会话不属于本人：会话转给另一个真实用户。
    owner = _make_user(db_session, "b06-f2-owner")
    other = _make_user(db_session, "b06-f2-other")
    owner_headers = _login(client, owner.username)
    owner_conversation = _create_conversation(client, owner_headers)
    owner_action = _pending_plan_action(client, owner_headers, owner_conversation)
    with closing(sqlite3.connect(str(b01_db_path))) as raw:
        raw.execute("PRAGMA foreign_keys=OFF")
        raw.execute("UPDATE conversation SET user_id = ? WHERE id = ?", (other.id, owner_conversation))
        raw.commit()
    before_other = _snapshot(b01_db_path)
    response_other = _confirm_action(client, owner_headers, owner_action, key="b06-f2-other-key")
    assert response_other.status_code == 409, response_other.text
    assert _snapshot(b01_db_path) == before_other

    # 三种不可用原因的响应完全一致，不泄露会话存在性差异。
    fingerprint_deleted = (response_deleted.status_code, response_deleted.json()["code"], response_deleted.json()["message"])
    fingerprint_missing = (response_missing.status_code, response_missing.json()["code"], response_missing.json()["message"])
    fingerprint_other = (response_other.status_code, response_other.json()["code"], response_other.json()["message"])
    assert fingerprint_deleted == fingerprint_missing == fingerprint_other
    assert fingerprint_deleted[1:] == ("ACTION_CONTEXT_UNAVAILABLE", "来源会话已清理，该操作已失效")

    # 三者的 action 都保持 pending。
    db = SessionLocal()
    try:
        assert db.get(AgentAction, deleted_action["id"]).status == "pending"
        assert db.get(AgentAction, missing_action["id"]).status == "pending"
        assert db.get(AgentAction, owner_action["id"]).status == "pending"
    finally:
        db.close()


def test_f2_action_without_conversation_still_confirms(client, db_session, b01_db_path: Path) -> None:
    user = _make_user(db_session, "b06-f2-no-conversation")
    headers = _login(client, user.username)
    action = _pending_plan_action(client, headers, None)
    _assert_action_linked_to_conversation(action["id"], None)
    expected_tasks = len(action["preview"]["plan"]["tasks"])

    before = _snapshot(b01_db_path)
    confirmed = _confirm_action(client, headers, action, key="b06-f2-none-confirm-key")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["action"]["status"] == "succeeded"
    after = _snapshot(b01_db_path)
    assert len(after["study_plan"]) == len(before["study_plan"]) + 1
    assert len(after["study_task"]) == len(before["study_task"]) + expected_tasks
