"""本人数据导出与清理。"""
from __future__ import annotations

import json
import logging
from contextlib import nullcontext
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel
from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from app.auth.service import Actor, audit, hash_password, require_student, verify_password
from app.conversations.service import message_view
from app.core.clock import clock, iso
from app.core.db import get_db
from app.core.errors import AppError, invalid
from app.core.storage import storage
from app.db.models import (
    AcademicImportBatch,
    AcademicImportRecord,
    Conversation,
    CitationClickLog,
    CourseMeeting,
    DailyCheckin,
    Document,
    DocumentChunk,
    DocumentSection,
    DocumentCrossRef,
    IngestionTask,
    DocumentVersion,
    FocusSession,
    GradeAttempt,
    Message,
    MutationRecord,
    StudyPlan,
    StudyTask,
    SyncOpLog,
    TrackTarget,
    User,
    UserLlmSetting,
    UserNotification,
    PersonalWikiPage,
    PersonalWikiSource,
    AuditLog,
)
from app.study.service import _sync_write_guard

router = APIRouter(prefix="/privacy", tags=["privacy"])

DELETE_SCOPES = frozenset({"personal_documents", "conversations", "study", "academics"})
ACADEMIC_COMMIT_ACTION = "academic.import.commit"

# 导出契约（冻结 §4.1）：逐节精确键集，既有键与新增两表的白名单字段都在这里；
# 任何未声明键、凭据键都拒绝输出。只检查键名，不检查字符串值——课程名
# "csrf_token" 等合法正文必须能正常导出。
_EXPORT_TOP_LEVEL = frozenset(
    {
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
        "academic_import_batches",
        "track_targets",
        "personal_wiki_pages",
    }
)
_EXPORT_SECTION_KEYS = {
    "personal_wiki_pages": frozenset({"id", "client_uuid", "slug", "title", "category", "body_md", "status",
                                     "source_document_ids", "version", "created_at", "updated_at"}),
    "track_targets": frozenset({"track_kind", "target_json", "updated_at"}),
    "profile": frozenset({"username", "display_name", "department", "grade", "role"}),
    "plans": frozenset({"id", "title", "goal", "start", "end"}),
    "tasks": frozenset({"id", "title", "date", "status"}),
    "focus_sessions": frozenset(
        {"id", "status", "target_minutes", "accumulated_seconds", "started_at"}
    ),
    "checkins": frozenset({"date", "note"}),
    "personal_documents": frozenset({"id", "title", "scope"}),
    "conversations": frozenset({"id", "scope", "title", "created_at"}),
    "messages": frozenset({"conversation_id", "role", "content", "created_at"}),
    "course_meetings": frozenset(
        {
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
    ),
    "grade_attempts": frozenset(
        {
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
    ),
    "academic_import_batches": frozenset(
        {
            "id",
            "kind",
            "term",
            "scope",
            "source_profile",
            "source_format",
            "source_file_sha256",
            "source_file_name",
            "status",
            "created_at",
        }
    ),
}
_EXPORT_SENSITIVE_KEYS = frozenset(
    {"password_hash", "token_hash", "csrf_token", "password", "token", "secret", "api_key",
     "api_key_ciphertext", "api_key_nonce", "session_token"}
)


def _export_contract_error(message: str, field: str | None = None) -> AppError:
    detail = {"field": field} if field is not None else {}
    return AppError("EXPORT_CONTRACT_VIOLATION", message, 500, detail)


def _assert_export_payload(payload: dict) -> None:
    if set(payload) != _EXPORT_TOP_LEVEL:
        extra = sorted(set(payload) - _EXPORT_TOP_LEVEL)
        missing = sorted(_EXPORT_TOP_LEVEL - set(payload))
        raise _export_contract_error("导出顶层键集与契约不一致", ",".join(extra + missing))
    for section, allowed in _EXPORT_SECTION_KEYS.items():
        value = payload[section]
        if section == "profile":
            if not isinstance(value, dict) or set(value) != allowed:
                raise _export_contract_error("导出 profile 键集与契约不一致", section)
            continue
        if not isinstance(value, list):
            raise _export_contract_error("导出列表字段类型不正确", section)
        for item in value:
            if not isinstance(item, dict) or set(item) != allowed:
                raise _export_contract_error("导出记录键集与契约不一致", section)
    _assert_no_sensitive_keys(payload)


def _assert_no_sensitive_keys(value) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in _EXPORT_SENSITIVE_KEYS:
                raise _export_contract_error("导出结构包含凭据字段", key)
            _assert_no_sensitive_keys(child)
    elif isinstance(value, list):
        for child in value:
            _assert_no_sensitive_keys(child)


class DeleteInput(BaseModel):
    password: str
    scopes: list[str] | None = None
    confirm: bool = False
    delete_account: bool = False


@router.get("/export")
def export_data(actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    # 导出不包含 UserLlmSetting 的任何字段，顶层 13 键契约保持不变。
    user = db.get(User, actor.user_id)
    if user is None:
        raise AppError("NOT_FOUND", "账号不存在", 404)

    plans = db.scalars(select(StudyPlan).where(StudyPlan.owner_id == user.id)).all()
    tasks = db.scalars(select(StudyTask).where(StudyTask.owner_id == user.id)).all()
    sessions = db.scalars(select(FocusSession).where(FocusSession.owner_id == user.id)).all()
    checkins = db.scalars(select(DailyCheckin).where(DailyCheckin.user_id == user.id)).all()
    # 实时查询同样要反映清理结果：已软删的会话/文档不再进入导出。
    conversations = db.scalars(
        select(Conversation).where(Conversation.user_id == user.id, Conversation.deleted_at.is_(None))
    ).all()
    documents = db.scalars(
        select(Document).where(
            Document.scope == "personal",
            Document.owner_id == user.id,
            Document.status == "active",
        )
    ).all()
    course_meetings = db.scalars(
        select(CourseMeeting)
        .where(CourseMeeting.user_id == user.id)
        .order_by(CourseMeeting.term, CourseMeeting.id)
    ).all()
    grade_attempts = db.scalars(
        select(GradeAttempt)
        .where(GradeAttempt.user_id == user.id)
        .order_by(GradeAttempt.term, GradeAttempt.id)
    ).all()
    academic_import_batches = db.scalars(
        select(AcademicImportBatch)
        .where(AcademicImportBatch.user_id == user.id)
        .order_by(AcademicImportBatch.created_at, AcademicImportBatch.id)
    ).all()
    track_targets = db.scalars(select(TrackTarget).where(TrackTarget.user_id == user.id)).all()

    messages = []
    for conversation in conversations:
        visible = select(Message).where(
            Message.conversation_id == conversation.id,
            Message.role.in_(("user", "assistant")), Message.reason_code != "rag_pending",
        ).order_by(Message.id)
        for message in db.scalars(visible):
            messages.append(
                {
                    "conversation_id": conversation.id,
                    "role": message.role,
                    "content": (message_view(db, message, actor=actor)["content"]
                                if message.role == "assistant" else message.content),
                    "created_at": iso(message.created_at),
                }
            )

    payload = {
        "personal_wiki_pages": [
            {**{k: getattr(row, k) for k in ("id", "client_uuid", "slug", "title", "category", "body_md", "status", "version")},
             "created_at": iso(row.created_at), "updated_at": iso(row.updated_at),
             "source_document_ids": list(db.scalars(select(PersonalWikiSource.document_id).join(
                 Document, Document.id == PersonalWikiSource.document_id).join(
                 DocumentVersion, DocumentVersion.id == PersonalWikiSource.version_id).where(
                 PersonalWikiSource.wiki_page_id == row.id, PersonalWikiSource.owner_id == user.id,
                 Document.scope == "personal", Document.owner_id == user.id, Document.status == "active",
                 DocumentVersion.document_id == Document.id, DocumentVersion.status.in_(("ready", "published"))))) }
            for row in db.scalars(select(PersonalWikiPage).where(PersonalWikiPage.owner_id == user.id,
                                                                PersonalWikiPage.deleted_at.is_(None)))
        ],
        "exported_at": iso(clock.now()),
        "track_targets": [
            {"track_kind": row.track_kind, "target_json": row.target_json, "updated_at": iso(row.updated_at)}
            for row in track_targets
        ],
        "profile": {
            "username": user.username,
            "display_name": user.display_name,
            "department": user.department,
            "grade": user.grade,
            "role": user.role,
        },
        "plans": [{"id": p.id, "title": p.title, "goal": p.goal, "start": p.start_date.isoformat(), "end": p.end_date.isoformat()} for p in plans],
        "tasks": [
            {"id": t.id, "title": t.title, "date": t.scheduled_date.isoformat(), "status": t.status}
            for t in tasks
        ],
        "focus_sessions": [
            {
                "id": s.id,
                "status": s.status,
                "target_minutes": s.target_minutes,
                "accumulated_seconds": s.accumulated_seconds,
                "started_at": iso(s.started_at),
            }
            for s in sessions
        ],
        "checkins": [{"date": c.local_date.isoformat(), "note": c.note} for c in checkins],
        "personal_documents": [{"id": d.id, "title": d.title, "scope": d.scope} for d in documents],
        "conversations": [
            {"id": c.id, "scope": c.scope, "title": c.title, "created_at": iso(c.created_at)} for c in conversations
        ],
        "messages": messages,
        "course_meetings": [
            {
                "id": row.id,
                "term": row.term,
                "course_name": row.course_name,
                "teacher": row.teacher,
                "location": row.location,
                "campus": row.campus,
                "weekday": row.weekday,
                "section_start": row.section_start,
                "section_end": row.section_end,
                "weeks_csv": row.weeks_csv,
                "created_at": iso(row.created_at),
                "updated_at": iso(row.updated_at),
            }
            for row in course_meetings
        ],
        "grade_attempts": [
            {
                "id": row.id,
                "term": row.term,
                "course_name": row.course_name,
                "course_kind": row.course_kind,
                "credit": row.credit,
                "score_raw": row.score_raw,
                "score_numeric": row.score_numeric,
                "gpa": row.gpa,
                "attempt_key": row.attempt_key,
                "created_at": iso(row.created_at),
                "updated_at": iso(row.updated_at),
            }
            for row in grade_attempts
        ],
        "academic_import_batches": [
            {
                "id": row.id,
                "kind": row.kind,
                "term": row.term,
                "scope": row.scope,
                "source_profile": row.source_profile,
                "source_format": row.source_format,
                "source_file_sha256": row.source_file_sha256,
                "source_file_name": row.source_file_name,
                "status": row.status,
                "created_at": iso(row.created_at),
            }
            for row in academic_import_batches
        ],
    }
    # 键级白名单 + 递归凭据键检查；合法正文（如 course_name="csrf_token"）不参与扫描。
    _assert_export_payload(payload)
    # 与 B1 preview 响应同一 FastAPI 编码器：Decimal 输出 JSON number，不做 default=str。
    text = json.dumps(jsonable_encoder(payload), ensure_ascii=False, indent=2)
    from fastapi.responses import Response

    return Response(
        content=text,
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="my-data.json"'},
    )


def _invalidate_mutations(db: Session, user_id: int) -> None:
    """把本人全部幂等行置为 invalidated；只改 status，不设 expires_at，不删行。

    只命中尚未失效的行（已 invalidated 的不重复处理）。SQL 批量更新避免逐行加载；
    本请求会话未加载 MutationRecord 实例，故不同步会话状态。
    """
    db.execute(
        update(MutationRecord)
        .where(MutationRecord.user_id == user_id, MutationRecord.status != "invalidated")
        .values(status="invalidated")
        .execution_options(synchronize_session=False)
    )


@router.post("/delete-request")
def delete_request(payload: DeleteInput, actor: Actor = Depends(require_student), db: Session = Depends(get_db)):
    # Share download/export serialization before taking any DB writer locks.
    # Verified download bytes and privacy commits consequently have one order.
    from app.admin.eval_candidates import export_lock, get_export_dir
    touches_conversations = payload.delete_account or payload.scopes is None or "conversations" in payload.scopes
    with export_lock(get_export_dir()) if touches_conversations else nullcontext():
        return _delete_request(payload, actor, db)


def _delete_request(payload: DeleteInput, actor: Actor, db: Session):
    user = db.get(User, actor.user_id)
    if user is None:
        raise AppError("NOT_FOUND", "账号不存在", 404)
    if not payload.confirm:
        raise invalid("需要显式确认清理范围")
    if not verify_password(payload.password, user.password_hash):
        raise AppError("PASSWORD_INVALID", "密码不正确，未执行任何清理", 422)
    # 冻结 §3.1：字段缺省 = 全集（含 academics）；显式 null/空数组/任何非法值
    # （含 ["study","bogus"] 混合）都 422，绝不沿用旧实现的“取交集放行”。
    if "scopes" in payload.model_fields_set:
        if payload.scopes is None or not payload.scopes:
            raise invalid("请选择至少一个清理范围")
        if any(scope not in DELETE_SCOPES for scope in payload.scopes):
            raise invalid("清理范围包含非法值")
        scopes = set(payload.scopes)
    else:
        scopes = set(DELETE_SCOPES)
    if payload.delete_account:
        # Account erasure uses the same explicit password/confirmation gate and
        # always encompasses every scope before the final user DELETE.
        scopes = set(DELETE_SCOPES)

    removed: dict[str, int] = {}
    failed_files = 0
    academic_commit_mutations_deleted = 0
    pending_files = []
    feed_events = []
    affected_failed_batches: set[str] = set()
    from app.core.db_locks import enter_user_write_tx
    from app.knowledge.service import cleanup_document_files
    # Authentication/password checks above are read-only; take the clean writer entry now.
    if scopes & {"personal_documents", "study", "conversations"}:
        enter_user_write_tx(db, actor.user_id)
    # 清理与幂等失效共享同一外层事务：任一步失败都整体回滚，绝不半成功。
    try:
        if "conversations" in scopes:
            from app.admin.eval_candidates import retract_candidates_for_user
            answer_ids = select(Message.id).join(Conversation, Conversation.id == Message.conversation_id).where(
                Conversation.user_id == user.id)
            db.execute(delete(CitationClickLog).where(or_(CitationClickLog.user_id == user.id,
                                                         CitationClickLog.answer_message_id.in_(answer_ids))))
            affected_failed_batches = retract_candidates_for_user(db, user.id)
            # Flush candidate deletion/retraction before any conversation/key
            # changes; SessionLocal intentionally has autoflush=False.
            db.flush()
        if "study" in scopes:
            _sync_write_guard(db, user.id)
            from app.community.service import retract_study_shares
            from app.study.focus import revoke_user_focus
            feed_events = retract_study_shares(db, user.id)
            revoke_user_focus(db, user.id, actor.school_id or 3442)
        if "personal_documents" in scopes:
            from app.wiki.service import privacy_purge
            privacy_purge(db, user.id)
            documents = db.scalars(
                select(Document).where(Document.scope == "personal", Document.owner_id == user.id)
            ).all()
            count = 0
            version_ids = select(DocumentVersion.id).join(Document, Document.id == DocumentVersion.document_id).where(
                Document.scope == "personal", Document.owner_id == user.id)
            db.execute(update(IngestionTask).where(IngestionTask.version_id.in_(version_ids)).values(
                status="canceled", lease_token=None, lease_expires_at=None, updated_at=clock.now().replace(tzinfo=None)))
            if documents:
                db.execute(version_ids.order_by(DocumentVersion.id).with_for_update()).all()
                db.execute(delete(DocumentCrossRef).where(DocumentCrossRef.from_version_id.in_(version_ids)))
                db.execute(delete(DocumentChunk).where(DocumentChunk.version_id.in_(version_ids)))
                db.execute(delete(DocumentSection).where(DocumentSection.version_id.in_(version_ids)))
            for document in documents:
                versions = db.scalars(select(DocumentVersion).where(DocumentVersion.document_id == document.id)).all()
                for version in versions:
                    pending_files.append((version.id, version.file_path))
                    version.status = "deleted"
                document.status = "deleted"
                count += 1
            removed["personal_documents"] = count

        if "conversations" in scopes:
            conversations = db.scalars(select(Conversation).where(Conversation.user_id == user.id)).all()
            for conversation in conversations:
                conversation.deleted_at = clock.now().replace(tzinfo=None)
            db.flush()
            if db.scalar(select(UserLlmSetting.id).where(UserLlmSetting.user_id == user.id)) is not None:
                db.query(UserLlmSetting).filter_by(user_id=user.id).delete()
            removed["conversations"] = len(conversations)

        if "study" in scopes:
            if db.scalar(select(UserNotification.id).where(UserNotification.user_id == user.id,
                                                           UserNotification.kind == "ddl_due").limit(1)) is not None:
                db.execute(delete(UserNotification).where(UserNotification.user_id == user.id,
                                                          UserNotification.kind == "ddl_due"))
            db.execute(update(SyncOpLog).where(
                SyncOpLog.user_id == user.id,
                SyncOpLog.entity.in_(("study_plan", "study_task", "focus_session", "daily_checkin")),
            ).values(result_json='{"status":"purged"}'))
            tasks = db.scalars(select(StudyTask).where(StudyTask.owner_id == user.id)).all()
            plans = db.scalars(select(StudyPlan).where(StudyPlan.owner_id == user.id)).all()
            sessions = db.scalars(select(FocusSession).where(FocusSession.owner_id == user.id)).all()
            checkins = db.scalars(select(DailyCheckin).where(DailyCheckin.user_id == user.id)).all()
            track_targets = db.scalars(select(TrackTarget).where(TrackTarget.user_id == user.id)).all()
            for item in tasks + plans + sessions + checkins + track_targets:
                db.delete(item)
            removed["study"] = len(tasks) + len(plans) + len(sessions) + len(checkins) + len(track_targets)

        if "academics" in scopes:
            if db.scalar(select(UserNotification.id).where(UserNotification.user_id == user.id,
                                                           UserNotification.kind == "class_soon").limit(1)) is not None:
                db.execute(delete(UserNotification).where(UserNotification.user_id == user.id,
                                                          UserNotification.kind == "class_soon"))
            # 冻结 §3.2：五步固定顺序，逐步显式条件 DELETE 并取 rowcount；
            # academic_import_record 无 user_id，只能按本人批次子查询限定。
            removed["course_meetings"] = int(
                db.execute(
                    delete(CourseMeeting).where(CourseMeeting.user_id == user.id)
                ).rowcount
                or 0
            )
            removed["grade_attempts"] = int(
                db.execute(
                    delete(GradeAttempt).where(GradeAttempt.user_id == user.id)
                ).rowcount
                or 0
            )
            removed["academic_import_records"] = int(
                db.execute(
                    delete(AcademicImportRecord).where(
                        AcademicImportRecord.batch_id.in_(
                            select(AcademicImportBatch.id).where(
                                AcademicImportBatch.user_id == user.id
                            )
                        )
                    )
                ).rowcount
                or 0
            )
            removed["academic_import_batches"] = int(
                db.execute(
                    delete(AcademicImportBatch).where(
                        AcademicImportBatch.user_id == user.id
                    )
                ).rowcount
                or 0
            )
            academic_commit_mutations_deleted = int(
                db.execute(
                    delete(MutationRecord).where(
                        MutationRecord.user_id == user.id,
                        MutationRecord.action == ACADEMIC_COMMIT_ACTION,
                    )
                ).rowcount
                or 0
            )

        # 清理接受后：本人全部旧键永久失效（即使本次只清理了部分范围）。
        # academics 只对本 action 开硬删例外；其余 action 仍保留行并置 invalidated。
        _invalidate_mutations(db, user.id)
        detail = {
            "scopes": sorted(scopes),
            "removed": removed,
            "failed_files": failed_files,
        }
        if "academics" in scopes:
            detail["academic_commit_mutations_deleted"] = academic_commit_mutations_deleted
        audit(
            db,
            user.id,
            "privacy.delete",
            "user",
            user.id,
            json.dumps(detail),
        )
        db.flush()
        audit_id = db.scalar(select(AuditLog.id).where(AuditLog.actor_id == user.id,
                AuditLog.action == "privacy.delete").order_by(AuditLog.id.desc()).limit(1))
        if payload.delete_account:
            # Keep only inaccessible cleanup tombstones when external files still
            # need acknowledgement. Otherwise User CASCADE would erase the reaper
            # pointer and turn a failed unlink into an untracked orphan.
            pending_version_ids = [vid for vid, path in pending_files if path]
            if pending_version_ids:
                db.execute(update(Document).where(
                    Document.owner_id == user.id, Document.scope == "personal", Document.status == "deleted",
                    Document.id.in_(select(DocumentVersion.document_id).where(
                        DocumentVersion.id.in_(pending_version_ids), DocumentVersion.file_path != "")),
                ).values(owner_id=None))
                db.flush()
            db.delete(user)
            db.flush()
        db.commit()
    except Exception:
        db.rollback()
        raise

    from app.community.ws import notify_room_event, close_user_connections
    for event in feed_events:
        notify_room_event(*event)
    close_user_connections(actor.user_id)

    if "conversations" in scopes:
        from app.admin.eval_candidates import finalize_privacy_retractions
        try:
            finalize_privacy_retractions(db, affected_failed_batches)
        except Exception:
            # DB retraction is authoritative: download gates already deny the
            # batch. Startup recovery retries the derived file reconciliation.
            logging.getLogger(__name__).critical("eval privacy file reconciliation failed", exc_info=True)
            raise

    failed_files = cleanup_document_files(db, actor.user_id, pending_files, via="inline")
    if failed_files:
        audit_row = db.get(AuditLog, audit_id)
        updated_detail = json.loads(audit_row.detail_json)
        updated_detail["failed_files"] = failed_files
        audit_row.detail_json = json.dumps(updated_detail)
        db.commit()

    return {
        "ok": True,
        "removed": removed,
        "scopes": sorted(scopes),
        "failed_files": failed_files,
        "note": "聊天室内已发送给其他人的消息按治理规则保留，不在本次清理范围内。",
    }
