"""M4-B2 candidate lifecycle and export gates, synthetic SQLite/files only."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tests.owner_support import Actor
from app.core.errors import AppError
from app.db.models import Conversation, EvalCandidate, Message, User


@pytest.fixture
def ec():
    from app.admin import eval_candidates
    return eval_candidates


@pytest.fixture
def admin(db_session):
    user = User(username="eval-admin", password_hash="synthetic", role="admin", display_name="审核员", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(user)
    db_session.commit()
    return Actor(user.id, "admin", 0, "active", user.username, user.display_name, "", "")


def manual(ec, db, actor, **payload):
    return ec.create_candidate(db, actor, {"source_type": "manual", "question": "学籍登记如何办理？", **payload})


def approved(ec, db, actor, **payload):
    item = manual(ec, db, actor, **payload)
    item = ec.patch_candidate(db, actor, item["id"], {"status": "labelled", "expected_version": item["version"], "expected_status": "answered", "golden_answer": "提交登记申请。", "gold_evidence_keys": ["registration-rule"]})
    return ec.patch_candidate(db, actor, item["id"], {"status": "approved", "expected_version": item["version"]})


def test_redacts_subject_and_pii_before_normalizing_and_deduplicates(ec, db_session, admin):
    subject = db_session.get(User, admin.user_id)
    subject.username, subject.display_name, subject.department = "student-secret", "张合成", "合成学院"
    db_session.flush()
    conv = Conversation(user_id=subject.id, scope="campus")
    db_session.add(conv)
    db_session.flush()
    db_session.add(Message(conversation_id=conv.id, role="user", content="张合成 student-secret 手机13812345678 邮箱abc@example.com 学号2026123456 如何登记？"))
    answer = Message(conversation_id=conv.id, role="assistant", content="联系13812345678", answer_status="refused", reason_code="NO_EVIDENCE")
    db_session.add(answer)
    db_session.commit()
    first = ec.create_candidate(db_session, admin, {"source_type": "knowledge_gap", "source_message_id": answer.id})
    second = ec.create_candidate(db_session, admin, {"source_type": "knowledge_gap", "source_message_id": answer.id})
    assert first["id"] == second["id"]
    assert second["occurrence_count"] == 2
    row = db_session.get(EvalCandidate, first["id"])
    for token in ("张合成", "student-secret", "13812345678", "abc@example.com", "2026123456"):
        assert token not in row.question_redacted
        assert token not in row.normalized_question
        assert token not in row.bad_answer_redacted
    assert row.status == "needs_review"
    assert row.redaction_version == "v1"
    assert row.sources_json == "[]"


@pytest.mark.parametrize("scope,deleted,status", [("personal", False, "answered"), ("campus", True, "answered"), ("campus", False, "rag_pending")])
def test_candidate_rejects_ineligible_source(ec, db_session, admin, scope, deleted, status):
    from app.core.clock import clock
    conv = Conversation(user_id=admin.user_id, scope=scope, deleted_at=clock.now().replace(tzinfo=None) if deleted else None)
    db_session.add(conv)
    db_session.flush()
    msg = Message(conversation_id=conv.id, role="assistant", content="synthetic", answer_status=status)
    db_session.add(msg)
    db_session.commit()
    with pytest.raises(AppError) as failure:
        ec.create_candidate(db_session, admin, {"source_type": "knowledge_gap", "source_message_id": msg.id})
    assert failure.value.status_code == 404


@pytest.mark.parametrize("field,value", [("question_redacted", "电话13812345678"), ("golden_answer", "abc@example.com"), ("expected_reason_code", "13812345678"), ("tags", ["13812345678"])])
def test_patch_rejects_raw_pii(ec, db_session, admin, field, value):
    item = manual(ec, db_session, admin)
    with pytest.raises(AppError) as failure:
        ec.patch_candidate(db_session, admin, item["id"], {"expected_version": item["version"], field: value})
    assert failure.value.code == "PII_DETECTED_IN_GOLDEN"
    assert failure.value.status_code == 422


def test_label_approve_cas_and_edit_requires_review(ec, db_session, admin):
    item = approved(ec, db_session, admin)
    assert item["status"] == "approved"
    assert item["reviewed_by"] == admin.user_id
    with pytest.raises(AppError) as failure:
        ec.patch_candidate(db_session, admin, item["id"], {"expected_version": 1, "status": "draft"})
    assert failure.value.code == "VERSION_CONFLICT"
    changed = ec.patch_candidate(db_session, admin, item["id"], {"expected_version": item["version"], "golden_answer": "更新登记申请。"})
    assert changed["status"] == "draft"
    assert changed["reviewed_by"] is None


@pytest.mark.parametrize("from_state,to_state", [("draft", "approved"), ("needs_review", "labelled"), ("approved", "exported"), ("exporting", "draft"), ("exported", "draft"), ("retracted", "draft"), ("rejected", "approved"), ("export_failed", "approved")])
def test_unlisted_admin_state_transitions_are_rejected(ec, db_session, admin, from_state, to_state):
    item = manual(ec, db_session, admin)
    row = db_session.get(EvalCandidate, item["id"])
    row.status = from_state
    db_session.commit()
    with pytest.raises(AppError) as failure:
        ec.patch_candidate(db_session, admin, row.id, {"status": to_state, "expected_version": row.version})
    assert failure.value.code == "INVALID_STATE_TRANSITION"


@pytest.mark.parametrize("state", ["exporting", "export_failed", "exported", "retracted"])
def test_delete_export_pipeline_forbidden(ec, db_session, admin, state):
    item = manual(ec, db_session, admin)
    db_session.get(EvalCandidate, item["id"]).status = state
    db_session.commit()
    with pytest.raises(AppError) as failure:
        ec.delete_candidate(db_session, admin, item["id"])
    assert failure.value.code == "CANNOT_DELETE_EXPORTED"


def test_export_roundtrip_whitelist_and_sha(ec, db_session, admin, tmp_path):
    item = approved(ec, db_session, admin)
    result = ec.export_candidates(db_session, admin, export_dir=tmp_path)
    assert result["exported_count"] == 1
    bid = result["batch_id"]
    data, filename = ec.download_export(db_session, bid, tmp_path)
    assert filename == f"batch-{bid}.jsonl"
    decoded = json.loads(data)
    assert decoded["question"] == "学籍登记如何办理？"
    for field in ("source_user_id", "source_message_id", "source_feedback_id", "query_snapshot_json", "quote_snapshot", "bad_answer_redacted", "sources"):
        assert field not in decoded
    assert db_session.get(EvalCandidate, item["id"]).status == "exported"
    manifest = json.loads((tmp_path / "batches.json").read_text(encoding="utf-8"))
    assert manifest[bid]["sha256"] == hashlib.sha256(data).hexdigest()
    assert ec.export_candidates(db_session, admin, export_dir=tmp_path)["exported_count"] == 0


@pytest.mark.parametrize("state,code", [("export_failed", "EXPORT_BATCH_QUARANTINED"), ("retracted", "EXPORT_BATCH_QUARANTINED"), ("exporting", "EXPORT_BATCH_NOT_READY"), ("approved", "EXPORT_BATCH_NOT_READY")])
def test_download_checks_db_state_even_if_manifest_exported(ec, db_session, admin, tmp_path, state, code):
    item = approved(ec, db_session, admin)
    bid = ec.export_candidates(db_session, admin, export_dir=tmp_path)["batch_id"]
    db_session.get(EvalCandidate, item["id"]).status = state
    db_session.commit()
    with pytest.raises(AppError) as failure:
        ec.download_export(db_session, bid, tmp_path)
    assert failure.value.code == code


def test_download_rehashes_and_rejects_traversal(ec, db_session, admin, tmp_path):
    approved(ec, db_session, admin)
    bid = ec.export_candidates(db_session, admin, export_dir=tmp_path)["batch_id"]
    (tmp_path / f"batch-{bid}.jsonl").write_bytes(b"tampered")
    with pytest.raises(AppError) as failure:
        ec.download_export(db_session, bid, tmp_path)
    assert failure.value.code == "EXPORT_INTEGRITY_FAILED"
    with pytest.raises(AppError) as failure:
        ec.download_export(db_session, "../batches.json", tmp_path)
    assert failure.value.code == "INVALID_BATCH_ID"


@pytest.mark.parametrize("manifest_raw", [b"broken", b"[]", b'{"bad": {}}'])
def test_corrupt_manifest_zero_mutations_and_503(ec, db_session, admin, tmp_path, manifest_raw):
    item = approved(ec, db_session, admin)
    (tmp_path / "batches.json").write_bytes(manifest_raw)
    (tmp_path / "orphan.jsonl").write_bytes(b"preserve")
    with ec.export_lock(tmp_path):
        with pytest.raises(AppError) as failure:
            ec.recover_pending_exports(db_session, tmp_path)
    assert failure.value.code == "EXPORT_MANIFEST_CORRUPTED"
    assert failure.value.status_code == 503
    assert db_session.get(EvalCandidate, item["id"]).status == "approved"
    assert (tmp_path / "batches.json").read_bytes() == manifest_raw
    assert (tmp_path / "orphan.jsonl").read_bytes() == b"preserve"
    with pytest.raises(AppError) as failure:
        ec.export_candidates(db_session, admin, export_dir=tmp_path)
    assert failure.value.code == "EXPORT_MANIFEST_CORRUPTED"


def test_recovery_requires_lock_and_unregistered_batch_rolls_back(ec, db_session, admin, tmp_path):
    item = approved(ec, db_session, admin)
    row = db_session.get(EvalCandidate, item["id"])
    row.status, row.export_batch = "exporting", "20261201T000000Z-abcdef"
    db_session.commit()
    target = tmp_path / f"batch-{row.export_batch}.jsonl"
    target.write_bytes(b"orphan")
    with pytest.raises(RuntimeError):
        ec.recover_pending_exports(db_session, tmp_path)
    with ec.export_lock(tmp_path):
        ec.recover_pending_exports(db_session, tmp_path)
    db_session.refresh(row)
    assert row.status == "approved"
    assert row.export_batch is None
    assert not target.exists()


@pytest.mark.parametrize("fault,reason", [("missing", "MANIFEST_FILE_MISSING"), ("unreadable", "MANIFEST_FILE_UNREADABLE"), ("sha", "MANIFEST_SHA_MISMATCH")])
def test_registered_corrupt_batch_quarantined(ec, db_session, admin, tmp_path, monkeypatch, fault, reason):
    from app.db.models import AuditLog
    from sqlalchemy import select
    item = approved(ec, db_session, admin)
    bid = ec.export_candidates(db_session, admin, export_dir=tmp_path)["batch_id"]
    row = db_session.get(EvalCandidate, item["id"])
    row.status = "exporting"
    db_session.commit()
    target = tmp_path / f"batch-{bid}.jsonl"
    if fault == "missing":
        target.unlink()
    elif fault == "sha":
        target.write_bytes(b"bad-sha")
    else:
        def unreadable(path):
            raise PermissionError("synthetic unreadable file")
        monkeypatch.setattr(ec, "_read_batch_bytes", unreadable)
    with ec.export_lock(tmp_path):
        ec.recover_pending_exports(db_session, tmp_path)
    db_session.refresh(row)
    assert row.status == "export_failed"
    assert row.export_error == reason
    assert json.loads((tmp_path / "batches.json").read_text(encoding="utf-8"))[bid]["status"] == "quarantined"
    audit_row = db_session.scalar(select(AuditLog).where(AuditLog.action == "eval.export.quarantined"))
    assert audit_row is not None
    assert json.loads(audit_row.detail_json)["reason"] == reason


def test_transaction_two_failure_recovers_without_reexport(ec, db_session, admin, tmp_path, monkeypatch):
    item = approved(ec, db_session, admin)
    original = ec._finish_export
    def failed(*args, **kwargs):
        raise RuntimeError("synthetic transaction two failure")
    monkeypatch.setattr(ec, "_finish_export", failed)
    with pytest.raises(RuntimeError):
        ec.export_candidates(db_session, admin, export_dir=tmp_path)
    row = db_session.get(EvalCandidate, item["id"])
    bid = row.export_batch
    before = (tmp_path / f"batch-{bid}.jsonl").read_bytes()
    monkeypatch.setattr(ec, "_finish_export", original)
    with ec.export_lock(tmp_path):
        ec.recover_pending_exports(db_session, tmp_path)
    db_session.refresh(row)
    assert row.status == "exported"
    assert (tmp_path / f"batch-{bid}.jsonl").read_bytes() == before


def test_manifest_write_failure_removes_orphan_and_reverts(ec, db_session, admin, tmp_path, monkeypatch):
    item = approved(ec, db_session, admin)
    original = ec._atomic_write
    def failed(path, data):
        if Path(path).name == "batches.json":
            raise OSError("synthetic manifest write failure")
        return original(path, data)
    monkeypatch.setattr(ec, "_atomic_write", failed)
    with pytest.raises(OSError):
        ec.export_candidates(db_session, admin, export_dir=tmp_path)
    db_session.expire_all()
    assert db_session.get(EvalCandidate, item["id"]).status == "approved"
    assert not list(tmp_path.glob("batch-*.jsonl*"))


def test_retract_export_and_failed_reopen_clear_manifest(ec, db_session, admin, tmp_path):
    item = approved(ec, db_session, admin)
    bid = ec.export_candidates(db_session, admin, export_dir=tmp_path)["batch_id"]
    row = db_session.get(EvalCandidate, item["id"])
    row.status = "export_failed"
    db_session.commit()
    changed = ec.patch_candidate(db_session, admin, item["id"], {"expected_version": row.version, "status": "retracted"}, export_dir=tmp_path)
    assert changed["status"] == "retracted"
    assert not (tmp_path / f"batch-{bid}.jsonl").exists()
    assert json.loads((tmp_path / "batches.json").read_text(encoding="utf-8"))[bid]["status"] == "cleared"
    retracted = json.loads((tmp_path / "retractions.jsonl").read_text(encoding="utf-8"))
    assert retracted["candidate_id"] == item["id"]
    with pytest.raises(AppError) as failure:
        ec.download_export(db_session, bid, tmp_path)
    assert failure.value.status_code == 410


@pytest.mark.parametrize("from_state,to_state", [("needs_review", "draft"), ("needs_review", "rejected"), ("draft", "rejected"), ("labelled", "draft"), ("labelled", "rejected"), ("approved", "draft"), ("approved", "rejected"), ("rejected", "draft"), ("export_failed", "draft"), ("exporting", "retracted"), ("exported", "retracted")])
def test_legal_manual_transitions(ec, db_session, admin, tmp_path, from_state, to_state):
    item = manual(ec, db_session, admin)
    row = db_session.get(EvalCandidate, item["id"])
    row.status = from_state
    db_session.commit()
    result = ec.patch_candidate(db_session, admin, row.id, {"expected_version": row.version, "status": to_state, "reject_reason": "不适合纳入评测"}, export_dir=tmp_path)
    assert result["status"] == to_state


@pytest.mark.parametrize("state", ["draft", "needs_review", "labelled", "approved", "rejected"])
def test_unexported_candidates_can_be_deleted(ec, db_session, admin, state):
    item = manual(ec, db_session, admin)
    db_session.get(EvalCandidate, item["id"]).status = state
    db_session.commit()
    assert ec.delete_candidate(db_session, admin, item["id"])["deleted"] is True
    assert db_session.get(EvalCandidate, item["id"]) is None


def test_export_does_not_overwrite_concurrent_privacy_retraction(ec, db_session, admin, tmp_path, monkeypatch):
    from app.core.db import SessionLocal
    item = approved(ec, db_session, admin)
    original = ec._finish_export
    def retract_before_finish(db, batch_id, sha256):
        with SessionLocal() as other:
            row = other.get(EvalCandidate, item["id"])
            row.status = "retracted"
            other.commit()
        original(db, batch_id, sha256)
    monkeypatch.setattr(ec, "_finish_export", retract_before_finish)
    result = ec.export_candidates(db_session, admin, export_dir=tmp_path)
    db_session.expire_all()
    assert db_session.get(EvalCandidate, item["id"]).status == "retracted"
    with pytest.raises(AppError) as failure:
        ec.download_export(db_session, result["batch_id"], tmp_path)
    assert failure.value.status_code == 410


def test_two_process_startup_recovery_serializes(ec, db_session, admin, tmp_path):
    item = approved(ec, db_session, admin)
    row = db_session.get(EvalCandidate, item["id"])
    row.status, row.export_batch = "exporting", "20261201T000000Z-abcdef"
    db_session.commit()
    (tmp_path / f"batch-{row.export_batch}.jsonl").write_bytes(b"orphan")
    child = '''
import json, sys, time
from pydantic_settings.sources.providers.dotenv import DotEnvSettingsSource
old = DotEnvSettingsSource.__init__
def no_dotenv(self, cls, *args, **kwargs):
    kwargs['env_file'] = None
    return old(self, cls, **kwargs)
DotEnvSettingsSource.__init__ = no_dotenv
from pathlib import Path
from app.admin.eval_candidates import export_lock, recover_pending_exports
from app.core.db import SessionLocal
directory = Path(sys.argv[1])
with export_lock(directory):
    start = time.monotonic()
    with SessionLocal() as db:
        recover_pending_exports(db, directory)
    time.sleep(0.15)
    end = time.monotonic()
print(json.dumps([start, end]))
'''
    cwd = Path(__file__).resolve().parents[1]
    args = [sys.executable, "-c", child, str(tmp_path)]
    first = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    second = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out1, error1 = first.communicate(timeout=20)
    out2, error2 = second.communicate(timeout=20)
    assert first.returncode == 0, error1
    assert second.returncode == 0, error2
    interval1, interval2 = json.loads(out1), json.loads(out2)
    assert interval1[1] <= interval2[0] or interval2[1] <= interval1[0]
    db_session.expire_all()
    assert db_session.get(EvalCandidate, item["id"]).status == "approved"
    assert not list(tmp_path.glob("batch-*.jsonl"))


def test_source_matches_request_id_before_legacy_predecessor(ec, db_session, admin):
    conv = Conversation(user_id=admin.user_id, scope="campus")
    db_session.add(conv)
    db_session.flush()
    db_session.add_all([
        Message(conversation_id=conv.id, role="user", request_id="request-a", content="第一问题的登记流程？"),
        Message(conversation_id=conv.id, role="user", request_id="request-b", content="第二问题的学费标准？"),
    ])
    db_session.flush()
    answer = Message(conversation_id=conv.id, role="assistant", request_id="request-a", content="拒答", answer_status="refused")
    db_session.add(answer)
    db_session.commit()
    result = ec.create_candidate(db_session, admin, {"message_id": answer.id})
    assert result["question_redacted"] == "第一问题的登记流程？"


@pytest.mark.parametrize("payload", [{"tags": ["张合成"]}, {"gold_evidence_keys": ["张合成"]}])
def test_patch_rejects_source_subject_in_arrays(ec, db_session, admin, payload):
    user = db_session.get(User, admin.user_id)
    user.display_name = "张合成"
    conv = Conversation(user_id=user.id, scope="campus")
    db_session.add(conv)
    db_session.flush()
    db_session.add(Message(conversation_id=conv.id, role="user", content="登记如何办理？"))
    msg = Message(conversation_id=conv.id, role="assistant", answer_status="refused", content="无法回答")
    db_session.add(msg)
    db_session.commit()
    item = ec.create_candidate(db_session, admin, {"message_id": msg.id})
    with pytest.raises(AppError) as failure:
        ec.patch_candidate(db_session, admin, item["id"], {"expected_version": item["version"], **payload})
    assert failure.value.code == "PII_DETECTED_IN_GOLDEN"


def test_source_supplied_school_must_match_and_pending_reason_is_ineligible(ec, db_session, admin):
    conv = Conversation(user_id=admin.user_id, scope="campus")
    db_session.add(conv)
    db_session.flush()
    db_session.add(Message(conversation_id=conv.id, role="user", content="登记如何办理？"))
    msg = Message(conversation_id=conv.id, role="assistant", answer_status="refused", content="无法回答")
    db_session.add(msg)
    db_session.commit()
    with pytest.raises(AppError) as failure:
        ec.create_candidate(db_session, admin, {"message_id": msg.id, "school_id": 999999})
    assert failure.value.status_code == 404
    msg.reason_code = "rag_pending"
    db_session.commit()
    with pytest.raises(AppError) as failure:
        ec.create_candidate(db_session, admin, {"message_id": msg.id})
    assert failure.value.status_code == 404


@pytest.mark.parametrize("state", ["exporting", "export_failed", "exported"])
def test_operational_state_self_transition_is_not_admin_action(ec, db_session, admin, state):
    item = manual(ec, db_session, admin)
    row = db_session.get(EvalCandidate, item["id"])
    row.status = state
    db_session.commit()
    with pytest.raises(AppError) as failure:
        ec.patch_candidate(db_session, admin, item["id"], {"expected_version": row.version, "status": state})
    assert failure.value.code == "INVALID_STATE_TRANSITION"


@pytest.mark.parametrize("payload", [{"source_type": []}, {"school_id": {}}, {"question": ["bad"]}, {"unknown": "field"}])
def test_create_rejects_malformed_inputs(ec, db_session, admin, payload):
    with pytest.raises(AppError) as failure:
        ec.create_candidate(db_session, admin, {"source_type": "manual", "question": "登记办法？", **payload})
    assert failure.value.status_code == 422


def test_patch_rejects_malformed_status(ec, db_session, admin):
    item = manual(ec, db_session, admin)
    with pytest.raises(AppError) as failure:
        ec.patch_candidate(db_session, admin, item["id"], {"expected_version": item["version"], "status": []})
    assert failure.value.status_code == 422


@pytest.mark.parametrize("payload", [{"expected_status": "bogus"}, {"expected_reason_code": "x" * 49}, {"source_type": "manual", "message_id": 1}])
def test_candidate_input_rejects_semantically_invalid_fields(ec, db_session, admin, payload):
    with pytest.raises(AppError) as failure:
        if "source_type" in payload:
            manual(ec, db_session, admin, **payload)
        else:
            item = manual(ec, db_session, admin)
            ec.patch_candidate(db_session, admin, item["id"], {"expected_version": item["version"], **payload})
    assert failure.value.status_code == 422


def test_recovery_clears_quarantined_batch_after_manual_reopen_commit(ec, db_session, admin, tmp_path):
    item = approved(ec, db_session, admin)
    bid = ec.export_candidates(db_session, admin, export_dir=tmp_path)["batch_id"]
    manifest = json.loads((tmp_path / "batches.json").read_text(encoding="utf-8"))
    manifest[bid]["status"] = "quarantined"
    (tmp_path / "batches.json").write_text(json.dumps(manifest), encoding="utf-8")
    row = db_session.get(EvalCandidate, item["id"])
    row.status, row.export_batch = "draft", None
    db_session.commit()
    with ec.export_lock(tmp_path):
        ec.recover_pending_exports(db_session, tmp_path)
    assert not (tmp_path / f"batch-{bid}.jsonl").exists()
    assert json.loads((tmp_path / "batches.json").read_text(encoding="utf-8"))[bid]["status"] == "cleared"


def test_recovery_finishes_cleared_manifest_file_unlink(ec, db_session, admin, tmp_path):
    approved(ec, db_session, admin)
    bid = ec.export_candidates(db_session, admin, export_dir=tmp_path)["batch_id"]
    manifest = json.loads((tmp_path / "batches.json").read_text(encoding="utf-8"))
    manifest[bid]["status"] = "cleared"
    (tmp_path / "batches.json").write_text(json.dumps(manifest), encoding="utf-8")
    with ec.export_lock(tmp_path):
        ec.recover_pending_exports(db_session, tmp_path)
    assert not (tmp_path / f"batch-{bid}.jsonl").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows byte-range locking")
def test_windows_lock_retries_contended_lock_beyond_native_ten_attempts(ec, tmp_path, monkeypatch):
    import errno
    import msvcrt
    import time
    original = msvcrt.locking
    attempts = []
    def contended(fd, mode, length):
        if mode != msvcrt.LK_UNLCK:
            attempts.append(mode)
            if len(attempts) < 12:
                raise OSError(errno.EACCES, "synthetic long contention")
        return original(fd, mode, length)
    monkeypatch.setattr(msvcrt, "locking", contended)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    with ec.export_lock(tmp_path):
        assert (tmp_path / ".export.lock").exists()
    assert len(attempts) == 12
