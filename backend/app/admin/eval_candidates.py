"""Redacted evaluation candidates and local, fail-closed export lifecycle.

The database owns lifecycle state. Every export filesystem mutation is protected
by the same cross-process lock; recovery callers must explicitly hold it.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import timezone
import errno
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
import unicodedata
from uuid import uuid4

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.auth.service import audit, require_admin
from app.core.clock import clock, iso
from app.core.config import settings
from app.core.db_locks import begin_write_tx
from app.core.errors import AppError, conflict, invalid, not_found
from app.db.models import Conversation, EvalCandidate, Feedback, Message, User

logger = logging.getLogger(__name__)
STATES = frozenset({"draft", "needs_review", "labelled", "approved", "exporting", "export_failed", "exported", "rejected", "retracted"})
UNEXPORTED_STATES = frozenset({"draft", "needs_review", "labelled", "approved", "rejected"})
BATCH_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6,16}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_TRANSITIONS = {
    "needs_review": {"draft", "rejected"},
    "draft": {"labelled", "rejected"},
    "labelled": {"approved", "draft", "rejected"},
    "approved": {"draft", "rejected"},
    "rejected": {"draft"},
    "exporting": {"retracted"},
    "export_failed": {"draft", "retracted"},
    "exported": {"retracted"},
    "retracted": set(),
}
_PII = (
    (re.compile(r"(?i)(?<![A-Z0-9._%+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}(?![A-Z0-9.-])"), "[EMAIL]"),
    (re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)"), "[PHONE]"),
    (re.compile(r"(?<![0-9A-Za-z])\d{17}[0-9Xx](?![0-9A-Za-z])"), "[ID]"),
    (re.compile(r"(?i)(学号|工号|身份证(?:号)?|student[_ -]?id)\s*[:：=]?\s*[A-Z0-9-]{5,}"), r"\1[ID]"),
    (re.compile(r"(?<!\d)\d{8,20}(?!\d)"), "[ID]"),
)
_lock_registry: dict[str, threading.RLock] = {}
_registry_guard = threading.Lock()
_held = threading.local()
export_subsystem_degraded = False


def _now():
    return clock.now().astimezone(timezone.utc).replace(tzinfo=None)


def redaction_v1(text: str, source_user=None) -> str:
    result = str(text or "")
    if source_user is not None:
        for field in ("username", "display_name", "department", "major"):
            token = getattr(source_user, field, "") or ""
            if len(token) >= 2 and token not in {"同学", "学生", "student", "admin"}:
                result = result.replace(token, "[SUBJECT]")
    for pattern, replacement in _PII:
        result = pattern.sub(replacement, result)
    return result


def normalize_question(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())[:512]


def get_export_dir() -> Path:
    return Path(os.environ.get("EVAL_EXPORT_DIR") or str(Path(settings.file_storage_root).parent / "eval"))


def _lock_key(export_dir) -> str:
    return str(Path(export_dir).resolve())


@contextmanager
def export_lock(export_dir):
    directory = Path(export_dir)
    key = _lock_key(directory)
    with _registry_guard:
        local_lock = _lock_registry.setdefault(key, threading.RLock())
    with local_lock:
        held = getattr(_held, "directories", {})
        if held.get(key, 0):
            held[key] += 1
            try:
                yield directory
            finally:
                held[key] -= 1
            return
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_path = directory / ".export.lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        stream = os.fdopen(fd, "r+b", buffering=0)
        try:
            if os.name == "nt":
                import msvcrt
                if os.fstat(fd).st_size == 0:
                    stream.write(b"\0")
                stream.seek(0)
                while True:
                    try:
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as exc:
                        if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                            raise
                        time.sleep(0.05)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX)
            held[key] = 1
            _held.directories = held
            try:
                yield directory
            finally:
                held.pop(key, None)
                if os.name == "nt":
                    stream.seek(0)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            stream.close()


def _require_lock(export_dir):
    if not getattr(_held, "directories", {}).get(_lock_key(export_dir)):
        raise RuntimeError("evaluation filesystem operation requires .export.lock")


def _fsync_directory(directory: Path):
    if os.name != "nt":
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _atomic_write(path: Path, data: bytes):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _manifest(export_dir) -> dict:
    global export_subsystem_degraded
    path = Path(export_dir) / "batches.json"
    try:
        if not path.exists():
            result = {}
        else:
            result = json.loads(path.read_bytes())
        if not isinstance(result, dict):
            raise ValueError("manifest is not a mapping")
        for bid, entry in result.items():
            if not isinstance(bid, str) or not BATCH_RE.fullmatch(bid) or not isinstance(entry, dict):
                raise ValueError("invalid manifest entry")
            required = {"batch_id", "filename", "sha256", "count", "status", "created_at"}
            if not required.issubset(entry) or entry["batch_id"] != bid:
                raise ValueError("incomplete manifest entry")
            if not isinstance(entry["filename"], str) or not isinstance(entry["sha256"], str) or not _SHA_RE.fullmatch(entry["sha256"]):
                raise ValueError("invalid manifest file metadata")
            if type(entry["count"]) is not int or entry["count"] < 0 or not isinstance(entry["status"], str) or not isinstance(entry["created_at"], str):
                raise ValueError("invalid manifest state metadata")
    except (OSError, ValueError, TypeError, UnicodeError) as exc:
        export_subsystem_degraded = True
        logger.critical("eval_export_manifest_corrupted", extra={"event": "eval_export_manifest_corrupted"})
        raise AppError("EXPORT_MANIFEST_CORRUPTED", "评测导出清单损坏，请联系管理员", 503) from exc
    export_subsystem_degraded = False
    return result


def _target(export_dir, entry) -> Path:
    directory = Path(export_dir).resolve()
    filename = entry.get("filename", "")
    target = directory / filename
    if target.resolve().parent != directory or Path(filename).name != filename or not filename.startswith("batch-") or not filename.endswith(".jsonl"):
        raise AppError("EXPORT_INTEGRITY_FAILED", "导出文件完整性校验失败", 409)
    return target


def _read_batch_bytes(path: Path) -> bytes:
    return path.read_bytes()


def _verify_file(export_dir, entry):
    try:
        target = _target(export_dir, entry)
        data = _read_batch_bytes(target)
    except FileNotFoundError:
        return None, "MANIFEST_FILE_MISSING"
    except (OSError, AppError):
        return None, "MANIFEST_FILE_UNREADABLE"
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        return None, "MANIFEST_SHA_MISMATCH"
    return data, None


def _start_tx(db):
    db.rollback()
    begin_write_tx(db)


def question_for_answer(db, msg):
    """A nonempty request ID must uniquely identify the preceding question."""
    stmt = select(Message).where(Message.conversation_id == msg.conversation_id,
        Message.role == 'user', Message.id < msg.id)
    if msg.request_id:
        rows = list(db.scalars(stmt.where(Message.request_id == msg.request_id).order_by(Message.id)))
        return rows[0] if rows and len({row.content for row in rows}) == 1 else None
    return db.scalar(stmt.order_by(Message.id.desc()).limit(1))


def feedback_candidate_ids(db, actor, records):
    """Batch page lookup: exact source first, then same-school redacted key."""
    ids, message_ids, keys = set(), set(), {}
    for record in records:
        ids.add(record.id); message_ids.add(record.message_id)
        msg = db.get(Message, record.message_id)
        question = question_for_answer(db, msg) if msg else None
        user = db.get(User, record.user_id)
        if question is not None:
            keys[record.id] = hashlib.sha256(normalize_question(redaction_v1(question.content, user)).encode()).hexdigest()
    if not ids: return {}
    rows = list(db.scalars(select(EvalCandidate).where(EvalCandidate.school_scope_id == actor.school_id,
        EvalCandidate.status != 'retracted', or_(EvalCandidate.source_feedback_id.in_(ids),
            EvalCandidate.source_message_id.in_(message_ids), EvalCandidate.dedup_key.in_(set(keys.values())))).order_by(EvalCandidate.id)))
    result = {}
    for record in records:
        exact = next((c for c in rows if c.source_feedback_id == record.id), None)
        exact = exact or next((c for c in rows if c.source_message_id == record.message_id), None)
        fallback = next((c for c in rows if c.dedup_key == keys.get(record.id)), None)
        result[record.id] = (exact or fallback).id if exact or fallback else None
    return result


def _visible_answer(db, actor, row):
    if db is None or actor is None or not row.source_message_id or not row.source_user_id:
        return ''
    msg = db.get(Message, row.source_message_id, populate_existing=True)
    conv = db.get(Conversation, msg.conversation_id, populate_existing=True) if msg else None
    user = db.get(User, row.source_user_id, populate_existing=True)
    if (msg is None or conv is None or user is None or conv.deleted_at is not None or conv.context_mode != "legacy" or conv.scope != 'campus'
            or conv.user_id != actor.user_id or user.id != conv.user_id or user.status != 'active'
            or user.school_id != actor.school_id or row.school_scope_id != actor.school_id
            or msg.role != 'assistant' or msg.answer_status == 'rag_pending' or msg.reason_code == 'rag_pending'):
        return ''
    from app.conversations.service import message_view
    return redaction_v1(message_view(db, msg, actor=actor)['content'], user)


def candidate_view(row, db=None, actor=None) -> dict:
    result = {field: getattr(row, field) for field in (
        "id", "school_id", "school_scope_id", "source_type", "source_ref", "question_redacted", "normalized_question",
        "bad_answer_redacted", "reason_code", "issue_type", "status", "expected_status", "expected_reason_code", "golden_answer",
        "redaction_version", "occurrence_count", "reject_reason", "version", "created_by", "reviewed_by", "export_batch", "export_error")}
    for field in ("created_at", "updated_at", "reviewed_at", "exported_at", "export_started_at"):
        result[field] = iso(getattr(row, field))
    for field in ("gold_evidence_keys", "tags", "retrieval_meta", "redaction_report"):
        result[field] = json.loads(getattr(row, field + "_json"))
    result['bad_answer_redacted'] = _visible_answer(db, actor, row)
    return result


def _source(db, payload, actor):
    source_type = payload.get("source_type") or ("feedback" if payload.get("source_feedback_id", payload.get("feedback_id")) else "knowledge_gap" if payload.get("source_message_id", payload.get("message_id", payload.get("sample_message_id"))) else "manual")
    if source_type not in {"manual", "feedback", "knowledge_gap"}:
        raise invalid("候选来源无效")
    feedback = None
    if source_type == "manual":
        if any(payload.get(key) for key in ("source_message_id", "message_id", "sample_message_id", "source_feedback_id", "feedback_id")):
            raise invalid("手工候选不能携带源指针")
        school_id = payload.get("school_id", settings.school_id)
        if school_id != settings.school_id:
            raise not_found()
        if school_id is not None:
            from app.db.models import School
            if type(school_id) is not int or db.get(School, school_id) is None:
                raise not_found()
        question = payload.get("question", payload.get("question_redacted", ""))
        return source_type, None, None, None, school_id, str(question or ""), "", "", ""
    if source_type == "feedback":
        fid = payload.get("source_feedback_id", payload.get("feedback_id"))
        feedback = db.get(Feedback, fid) if type(fid) is int else None
        if feedback is None or feedback.rating != 'down':
            raise not_found()
        mid = feedback.message_id
        if any(key in payload and payload[key] != feedback.id for key in ('feedback_id','source_feedback_id')):
            raise not_found()
    else:
        mid = payload.get("source_message_id", payload.get("message_id", payload.get("sample_message_id")))
    msg = db.get(Message, mid) if type(mid) is int else None
    if any(key in payload and payload[key] != mid for key in ('source_message_id','message_id','sample_message_id')):
        raise not_found()
    conv = db.get(Conversation, msg.conversation_id) if msg else None
    if msg is None or conv is None or conv.deleted_at is not None or conv.context_mode != "legacy" or conv.scope != "campus" or msg.role != "assistant" or msg.answer_status == "rag_pending":
        raise not_found()
    user = db.scalar(select(User).where(User.id == conv.user_id).with_for_update())
    if user is None or user.id != actor.user_id or user.school_id != settings.school_id or user.status != "active" or (feedback and feedback.user_id != user.id):
        raise not_found()
    if msg.reason_code == "rag_pending" or ("school_id" in payload and payload["school_id"] != user.school_id):
        raise not_found()
    question = question_for_answer(db, msg)
    if question is None:
        raise not_found("原问题不存在")
    from app.conversations.service import message_view
    return source_type, msg, feedback, user, user.school_id, question.content, message_view(db, msg, actor=actor)['content'], msg.reason_code or "", feedback.issue_type if feedback else ""


def create_candidate(db, actor, payload: dict) -> dict:
    require_admin(actor)
    allowed = {"source_type", "source_message_id", "message_id", "sample_message_id", "source_feedback_id", "feedback_id", "school_id", "question", "question_redacted", "gap_key"}
    if not isinstance(payload, dict) or set(payload) - allowed:
        raise invalid("未知候选字段")
    if "source_type" in payload and (not isinstance(payload["source_type"], str) or payload["source_type"] not in {"manual", "feedback", "knowledge_gap"}):
        raise invalid("候选来源无效")
    for key in ("source_message_id", "message_id", "sample_message_id", "source_feedback_id", "feedback_id", "school_id"):
        if key in payload and payload[key] is not None and (type(payload[key]) is not int or not 0 < payload[key] <= 9223372036854775807):
            raise invalid("源编号无效")
    for key in ("question", "question_redacted", "gap_key"):
        if key in payload and not isinstance(payload[key], str):
            raise invalid("问题必须是文本")
    with export_lock(get_export_dir()):
        return _create_candidate(db, actor, payload)


def _create_candidate(db, actor, payload: dict) -> dict:
    try:
        _start_tx(db)
        source_type, msg, feedback, user, school_id, question, answer, reason, issue = _source(db, payload, actor)
        redacted = redaction_v1(question, user)
        normalized = normalize_question(redacted)
        if not normalized or len(redacted) > 12000:
            raise invalid("问题不能为空或过长")
        dedup = hashlib.sha256(normalized.encode()).hexdigest()
        scope = school_id or 0
        existing = db.scalar(select(EvalCandidate).where(EvalCandidate.school_scope_id == scope, EvalCandidate.dedup_key == dedup).with_for_update())
        if existing is not None:
            if existing.status == 'retracted':
                raise conflict('候选已撤回', 'INVALID_STATE_TRANSITION')
            existing.occurrence_count += 1
            existing.version += 1
            existing.updated_at = _now()
            db.commit()
            return candidate_view(existing, db, actor)
        changed = redacted != question or redaction_v1(answer, user) != answer
        status = "needs_review" if source_type != "manual" or changed else "draft"
        row = EvalCandidate(school_id=school_id, school_scope_id=scope, source_type=source_type,
                            source_ref=(f"{source_type}:{feedback.id if feedback else msg.id}" if msg else ""),
                            source_user_id=user.id if user else None, source_message_id=msg.id if msg else None,
                            source_feedback_id=feedback.id if feedback else None, question_redacted=redacted,
                            normalized_question=normalized, bad_answer_redacted=redaction_v1(answer, user),
                            retrieval_meta_json="{}", reason_code=redaction_v1(reason, user)[:48], issue_type=redaction_v1(issue, user)[:24],
                            status=status, dedup_key=dedup, created_by=actor.user_id,
                            redaction_report_json=json.dumps({"changed": changed}), sources_json="[]", version=1, occurrence_count=1)
        db.add(row)
        db.commit()
        return candidate_view(row, db, actor)
    except IntegrityError:
        db.rollback()
        # Unique key races are resolved by a fresh locked transaction.
        _start_tx(db)
        existing = db.scalar(select(EvalCandidate).where(EvalCandidate.school_scope_id == scope, EvalCandidate.dedup_key == dedup).with_for_update())
        if existing is None:
            db.rollback()
            raise
        if existing.status == 'retracted':
            db.rollback()
            raise conflict('候选已撤回', 'INVALID_STATE_TRANSITION')
        existing.occurrence_count += 1
        existing.version += 1
        db.commit()
        return candidate_view(existing, db, actor)
    except BaseException:
        db.rollback()
        raise


def list_candidates(db, *, actor=None, status=None, school_id=None, page=1, page_size=50):
    if school_id is not None and school_id != settings.school_id:
        raise not_found()
    school_id = settings.school_id
    if status is not None and (not isinstance(status, str) or status not in STATES):
        raise invalid("候选状态无效")
    if school_id is not None and (type(school_id) is not int or school_id < 0):
        raise invalid("学校编号无效")
    if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 200:
        raise invalid("分页参数无效")
    conditions = []
    if status:
        conditions.append(EvalCandidate.status == status)
    if school_id is not None:
        conditions.append(EvalCandidate.school_scope_id == school_id)
    total = db.scalar(select(func.count()).select_from(EvalCandidate).where(*conditions))
    rows = db.scalars(select(EvalCandidate).where(*conditions).order_by(EvalCandidate.id.desc()).offset((page-1)*page_size).limit(page_size)).all()
    return {"items": [candidate_view(row, db, actor) for row in rows], "total": total, "page": page, "page_size": page_size}


def _validate_truth(values):
    status = values["expected_status"]
    if status not in {"answered", "refused", "clarify"}:
        raise invalid("必须标注预期回答状态")
    if status == "answered" and (not values["golden_answer"].strip() or not values["gold_evidence_keys"]):
        raise invalid("回答真值需要答案与证据键")
    if status in {"refused", "clarify"} and not values["expected_reason_code"].strip():
        raise invalid("拒答或澄清需要原因码")


def patch_candidate(db, actor, candidate_id, payload: dict, *, export_dir=None):
    require_admin(actor)
    directory = Path(export_dir) if export_dir is not None else get_export_dir()
    fields = {"question_redacted", "golden_answer", "expected_status", "expected_reason_code", "gold_evidence_keys", "tags", "reject_reason"}
    allowed = fields | {"status", "expected_version"}
    if not isinstance(payload, dict) or set(payload) - allowed:
        raise invalid("未知候选字段")
    if "status" in payload and not isinstance(payload["status"], str):
        raise invalid("候选状态无效")
    if "expected_status" in payload and (not isinstance(payload["expected_status"], str) or payload["expected_status"] not in {"", "answered", "refused", "clarify"}):
        raise invalid("预期状态无效")
    if isinstance(payload.get("expected_reason_code"), str) and len(payload["expected_reason_code"]) > 48:
        raise invalid("预期原因码过长")
    version = payload.get("expected_version")
    if type(version) is not int or version < 1:
        raise invalid("需要有效 expected_version")
    for field in fields & payload.keys():
        value = payload[field]
        if field in {"tags", "gold_evidence_keys"}:
            if not isinstance(value, list) or len(value) > 50 or any(not isinstance(v, str) or len(v) > 200 for v in value):
                raise invalid("列表标注无效")
            text = " ".join(value)
        else:
            if not isinstance(value, str) or len(value) > (12000 if field in {"question_redacted", "golden_answer"} else 300):
                raise invalid("标注文本无效")
            text = value
        if redaction_v1(text) != text:
            raise invalid("标注含个人敏感信息", "PII_DETECTED_IN_GOLDEN")
    with export_lock(directory):
        try:
            _start_tx(db)
            row = db.scalar(select(EvalCandidate).where(EvalCandidate.id == candidate_id, EvalCandidate.school_scope_id == settings.school_id).with_for_update())
            if row is None:
                raise not_found()
            if row.version != version:
                raise conflict("候选已更新，请刷新", "VERSION_CONFLICT")
            previous = row.status
            destination = payload.get("status", previous)
            content_changed = bool((fields - {"reject_reason"}) & payload.keys())
            if previous == "approved" and content_changed:
                if destination not in {"approved", "draft"}:
                    raise conflict("状态不可转移", "INVALID_STATE_TRANSITION")
                destination = "draft"
            if destination not in STATES or (destination != previous and destination not in _TRANSITIONS[previous]) or previous == "retracted" or ("status" in payload and destination == previous and previous in {"exporting", "export_failed", "exported"}):
                raise conflict("状态不可转移", "INVALID_STATE_TRANSITION")
            if content_changed and previous in {"exporting", "export_failed", "exported"}:
                raise conflict("导出管线中的候选不可编辑", "INVALID_STATE_TRANSITION")
            if previous == "export_failed":
                _manifest(directory)
            values = {field: payload.get(field, json.loads(getattr(row, field + "_json")) if field in {"tags", "gold_evidence_keys"} else getattr(row, field)) for field in fields}
            if not values["question_redacted"].strip():
                raise invalid("问题不能为空")
            source_user = db.get(User, row.source_user_id) if row.source_user_id else None
            for field in ("question_redacted", "golden_answer", "expected_reason_code", "tags", "gold_evidence_keys", "reject_reason"):
                value = " ".join(values[field]) if field in {"tags", "gold_evidence_keys"} else values[field]
                if redaction_v1(value, source_user) != value:
                    raise invalid("标注含源主体信息", "PII_DETECTED_IN_GOLDEN")
            if destination in {"labelled", "approved"}:
                _validate_truth(values)
            if destination == "rejected" and not values["reject_reason"].strip():
                raise invalid("拒绝需要原因")
            changes = {key: value for key, value in values.items() if key not in {"tags", "gold_evidence_keys"}}
            changes.update(tags_json=json.dumps(values["tags"], ensure_ascii=False), gold_evidence_keys_json=json.dumps(values["gold_evidence_keys"], ensure_ascii=False),
                           status=destination, version=version+1, updated_at=_now())
            if "question_redacted" in payload:
                changes["normalized_question"] = normalize_question(values["question_redacted"])
                changes["dedup_key"] = hashlib.sha256(changes["normalized_question"].encode()).hexdigest()
            if destination == "approved":
                changes.update(reviewed_by=actor.user_id, reviewed_at=_now())
            if destination in {"draft", "rejected"}:
                changes.update(reviewed_by=None, reviewed_at=None)
            if previous == "rejected" and destination == "draft":
                changes["reject_reason"] = ""
            batch = row.export_batch
            if previous == "export_failed" and destination == "draft":
                changes.update(export_batch=None, export_started_at=None, export_error="", export_sha256=None, exported_at=None)
            if destination == "retracted":
                changes.update(source_user_id=None, source_message_id=None, source_feedback_id=None, source_ref="", sources_json="[]")
            result = db.execute(update(EvalCandidate).where(EvalCandidate.id == row.id, EvalCandidate.version == version).values(**changes))
            if result.rowcount != 1:
                raise conflict("候选已更新，请刷新", "VERSION_CONFLICT")
            db.commit()
            if previous == "export_failed" and destination in {"draft", "retracted"} and batch:
                clear_quarantined_batch(directory, batch)
            if destination == "retracted":
                sync_retractions_file(db, directory)
            db.expire_all()
            return candidate_view(db.get(EvalCandidate, candidate_id), db, actor)
        except IntegrityError as exc:
            db.rollback()
            raise conflict("同学校已有相同脱敏问题", "DUPLICATE_CANDIDATE") from exc
        except BaseException:
            db.rollback()
            raise


def delete_candidate(db, actor, candidate_id):
    require_admin(actor)
    try:
        _start_tx(db)
        row = db.scalar(select(EvalCandidate).where(EvalCandidate.id == candidate_id, EvalCandidate.school_scope_id == settings.school_id).with_for_update())
        if row is None:
            raise not_found()
        if row.status not in UNEXPORTED_STATES:
            raise conflict("已进入导出管线，不能物理删除", "CANNOT_DELETE_EXPORTED")
        db.delete(row)
        db.commit()
        return {"deleted": True, "id": candidate_id}
    except BaseException:
        db.rollback()
        raise


def sync_retractions_file(db, export_dir):
    _require_lock(export_dir)
    _manifest(export_dir)
    rows = db.scalars(select(EvalCandidate).where(EvalCandidate.status == "retracted", EvalCandidate.export_batch.is_not(None)).order_by(EvalCandidate.id)).all()
    data = b"".join(_json_bytes({"candidate_id": row.id, "batch_id": row.export_batch, "status": "retracted", "retracted_at": iso(row.updated_at)}) + b"\n" for row in rows)
    _atomic_write(Path(export_dir) / "retractions.jsonl", data)


def clear_quarantined_batch(export_dir, batch_id):
    _require_lock(export_dir)
    if not BATCH_RE.fullmatch(batch_id):
        raise AppError("INVALID_BATCH_ID", "批次编号无效", 400)
    manifest = _manifest(export_dir)
    if batch_id in manifest:
        manifest[batch_id]["status"] = "cleared"
        _atomic_write(Path(export_dir) / "batches.json", _json_bytes(manifest))
    (Path(export_dir) / f"batch-{batch_id}.jsonl").unlink(missing_ok=True)
    (Path(export_dir) / f"batch-{batch_id}.jsonl.tmp").unlink(missing_ok=True)
    _fsync_directory(Path(export_dir))


def _finish_export(db, batch_id, sha256):
    try:
        _start_tx(db)
        db.execute(update(EvalCandidate).where(EvalCandidate.export_batch == batch_id, EvalCandidate.status == "exporting").values(status="exported", exported_at=_now(), export_sha256=sha256, export_error="", version=EvalCandidate.version+1, updated_at=_now()))
        db.commit()
    except BaseException:
        db.rollback()
        raise


def recover_pending_exports(db, export_dir):
    _require_lock(export_dir)
    manifest = _manifest(export_dir)  # D: before any database mutation or file deletion.
    db.rollback()
    batches = db.scalars(select(EvalCandidate.export_batch).where(EvalCandidate.status == "exporting").distinct()).all()
    for batch_id in batches:
        if not batch_id or not BATCH_RE.fullmatch(batch_id):
            raise AppError("EXPORT_MANIFEST_CORRUPTED", "导出批次元数据无效", 503)
        entry = manifest.get(batch_id)
        if entry is None:
            for suffix in (".jsonl.tmp", ".jsonl"):
                (Path(export_dir) / f"batch-{batch_id}{suffix}").unlink(missing_ok=True)
            _start_tx(db)
            db.execute(update(EvalCandidate).where(EvalCandidate.export_batch == batch_id, EvalCandidate.status == "exporting").values(status="approved", export_batch=None, export_started_at=None, export_error="", export_sha256=None, version=EvalCandidate.version+1, updated_at=_now()))
            db.commit()
        else:
            _, reason = _verify_file(export_dir, entry)
            if entry["status"] == "exported" and reason is None:
                _finish_export(db, batch_id, entry["sha256"])
            else:
                reason = reason or "MANIFEST_SHA_MISMATCH"
                manifest[batch_id]["status"] = "quarantined"
                _atomic_write(Path(export_dir) / "batches.json", _json_bytes(manifest))
                _start_tx(db)
                db.execute(update(EvalCandidate).where(EvalCandidate.export_batch == batch_id, EvalCandidate.status == "exporting").values(status="export_failed", export_error=reason, version=EvalCandidate.version+1, updated_at=_now()))
                audit(db, None, "eval.export.quarantined", "eval_candidate", detail=json.dumps({"batch_id": batch_id, "reason": reason}))
                db.commit()
                logger.error("eval_export_quarantined", extra={"event": "eval_export_quarantined", "batch_id": batch_id, "reason": reason})
    # Repair a crash after the privacy DB commit but before clearing files.
    for batch_id, entry in list(manifest.items()):
        if entry["status"] == "cleared":
            clear_quarantined_batch(export_dir, batch_id)
            continue
        if entry["status"] != "quarantined":
            continue
        states = db.scalars(select(EvalCandidate.status).where(EvalCandidate.export_batch == batch_id)).all()
        if not states or all(state == "retracted" for state in states):
            clear_quarantined_batch(export_dir, batch_id)
    sync_retractions_file(db, export_dir)
    return {"recovered_batches": len(batches)}


def _export_record(row):
    return {"candidate_id": row.id, "question": row.question_redacted, "expected_status": row.expected_status,
            "expected_reason_code": row.expected_reason_code, "golden_answer": row.golden_answer,
            "gold_evidence_keys": json.loads(row.gold_evidence_keys_json), "tags": json.loads(row.tags_json),
            "redaction_version": row.redaction_version, "school_scope_id": row.school_scope_id}


def export_candidates(db, actor, payload=None, *, export_dir=None):
    require_admin(actor)
    payload = payload or {}
    if not isinstance(payload, dict) or set(payload) - {"school_id", "ids", "limit"}:
        raise invalid("未知导出参数")
    if payload.get('school_id', settings.school_id) != settings.school_id:
        raise not_found()
    payload = {**payload, 'school_id': settings.school_id}
    if payload.get("school_id") is not None and (type(payload["school_id"]) is not int or payload["school_id"] < 0):
        raise invalid("学校编号无效")
    limit = payload.get("limit", 1000)
    if type(limit) is not int or not 1 <= limit <= 5000:
        raise invalid("导出数量无效")
    ids = payload.get("ids")
    if ids is not None and (not isinstance(ids, list) or len(ids) > 5000 or any(type(v) is not int or v <= 0 for v in ids)):
        raise invalid("候选编号列表无效")
    directory = Path(export_dir) if export_dir is not None else get_export_dir()
    with export_lock(directory):
        recover_pending_exports(db, directory)
        manifest = _manifest(directory)
        try:
            _start_tx(db)
            query = select(EvalCandidate).where(EvalCandidate.status == "approved")
            if payload.get("school_id") is not None:
                query = query.where(EvalCandidate.school_scope_id == payload["school_id"])
            if ids is not None:
                query = query.where(EvalCandidate.id.in_(ids))
            rows = db.scalars(query.order_by(EvalCandidate.id).limit(limit).with_for_update(skip_locked=True)).all()
            if not rows:
                db.rollback()
                return {"exported_count": 0, "batch_id": None, "filename": None}
            batch_id = clock.now().astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:12]
            data = b"".join(_json_bytes(_export_record(row)) + b"\n" for row in rows)
            for row in rows:
                row.status, row.export_batch, row.export_started_at = "exporting", batch_id, _now()
                row.export_error = ""
                row.version += 1
                row.updated_at = _now()
            db.commit()  # Transaction 1 reserves exactly the rows encoded above.
        except BaseException:
            db.rollback()
            raise
        filename = f"batch-{batch_id}.jsonl"
        sha = hashlib.sha256(data).hexdigest()
        try:
            _atomic_write(directory / filename, data)
            manifest[batch_id] = {"batch_id": batch_id, "filename": filename, "sha256": sha, "count": len(rows), "status": "exported", "created_at": iso(_now())}
            _atomic_write(directory / "batches.json", _json_bytes(manifest))
        except BaseException:
            # If replacement succeeded but directory fsync failed, registered data
            # is authoritative and must be recovered, never silently re-exported.
            registered = _manifest(directory).get(batch_id)
            if registered is None:
                for suffix in (".jsonl.tmp", ".jsonl"):
                    (directory / f"batch-{batch_id}{suffix}").unlink(missing_ok=True)
                _start_tx(db)
                db.execute(update(EvalCandidate).where(EvalCandidate.export_batch == batch_id, EvalCandidate.status == "exporting").values(status="approved", export_batch=None, export_started_at=None, export_error="", version=EvalCandidate.version+1, updated_at=_now()))
                db.commit()
            raise
        _finish_export(db, batch_id, sha)  # Transaction 2; recovery A owns failures.
        return {"exported_count": len(rows), "batch_id": batch_id, "filename": filename, "sha256": sha}


def download_export(db, batch_id, export_dir=None):
    if not isinstance(batch_id, str) or not BATCH_RE.fullmatch(batch_id):
        raise AppError("INVALID_BATCH_ID", "批次编号无效", 400)
    directory = Path(export_dir) if export_dir is not None else get_export_dir()
    with export_lock(directory):
        manifest = _manifest(directory)
        entry = manifest.get(batch_id)
        if entry is None:
            raise not_found()
        if entry["status"] in {"quarantined", "cleared"}:
            raise AppError("EXPORT_BATCH_QUARANTINED", "批次已隔离或撤回", 410)
        if entry["status"] != "exported":
            raise conflict("批次尚未完成导出", "EXPORT_BATCH_NOT_READY")
        db.rollback()
        if db.scalar(select(EvalCandidate.id).where(EvalCandidate.export_batch == batch_id,
                EvalCandidate.school_scope_id != settings.school_id).limit(1)) is not None:
            raise not_found()
        states = db.scalars(select(EvalCandidate.status).where(EvalCandidate.export_batch == batch_id)).all()
        if any(state in {"export_failed", "retracted"} for state in states):
            raise AppError("EXPORT_BATCH_QUARANTINED", "批次已隔离或撤回", 410)
        if not states or any(state != "exported" for state in states):
            raise conflict("批次尚未完成导出", "EXPORT_BATCH_NOT_READY")
        data, reason = _verify_file(directory, entry)
        if reason:
            logger.error("eval_download_integrity_failed", extra={"event": "eval_download_integrity_failed", "batch_id": batch_id, "reason": reason})
            raise conflict("导出文件完整性校验失败", "EXPORT_INTEGRITY_FAILED")
        return data, entry["filename"]


def retract_candidates_for_user(db, user_id):
    """Caller owns transaction and click-first ordering; never commits here."""
    messages = select(Message.id).join(Conversation, Message.conversation_id == Conversation.id).where(Conversation.user_id == user_id)
    feedback = select(Feedback.id).where(or_(Feedback.user_id == user_id, Feedback.message_id.in_(messages)))
    rows = db.scalars(select(EvalCandidate).where(or_(EvalCandidate.source_user_id == user_id, EvalCandidate.source_message_id.in_(messages), EvalCandidate.source_feedback_id.in_(feedback))).order_by(EvalCandidate.id).with_for_update()).all()
    failed_batches = set()
    for row in rows:
        if row.status in UNEXPORTED_STATES:
            db.delete(row)
            continue
        if row.status == "export_failed" and row.export_batch:
            failed_batches.add(row.export_batch)
        if row.status != "retracted":
            row.status = "retracted"
            row.version += 1
            row.updated_at = _now()
        row.source_user_id = row.source_message_id = row.source_feedback_id = None
        row.source_ref, row.sources_json = "", "[]"
    db.flush()
    return failed_batches


def finalize_privacy_retractions(db, affected_failed_batches, export_dir=None):
    directory = Path(export_dir) if export_dir is not None else get_export_dir()
    with export_lock(directory):
        _manifest(directory)
        for bid in sorted(affected_failed_batches):
            states = db.scalars(select(EvalCandidate.status).where(EvalCandidate.export_batch == bid)).all()
            if states and all(state == "retracted" for state in states):
                clear_quarantined_batch(directory, bid)
        sync_retractions_file(db, directory)
