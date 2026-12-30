"""会话与问答：四类结果、引用快照、反馈。"""
from __future__ import annotations

import json
import time
import hashlib
from datetime import datetime, timedelta, timezone
from collections.abc import Callable

from sqlalchemy import bindparam, select, text as sql_text, delete
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.auth.service import Actor, audit, effective_school_id
from app.core import db_locks, idempotency
from app.core.clock import clock, iso
from app.core.config import settings
from app.core.crypto import decrypt_secret
from app.core.errors import AppError, conflict, invalid, not_found
from app.db.models import (
    Conversation,
    ConversationTurn,
    Feedback,
    Message,
    MessageCitation,
    MutationRecord,
    RetrievalRecord,
    UserLlmSetting,
    RetrievalTicketUse,
    DocumentChunk,
    Document,
    DocumentVersion,
)
from app.knowledge import service as knowledge
from app.knowledge.sources import citation_source_projection, historical_source
from app.rag import retrieval
from app.rag.answering import MockLLMProvider, OpenAICompatibleLLMProvider, build_answer, validate_citations
from app.rag.answering import build_prompts, result_from_text, get_llm
from app.rag import tickets
from app.projects import service as projects
from app.conversations import snapshots as inputs

SCOPES = {"campus", "personal", "study"}
MAX_CONTENT = 2000
_generation_hook: Callable[[], None] | None = None


def set_generation_hook(hook: Callable[[], None] | None) -> None:
    global _generation_hook
    _generation_hook = hook


def _new_metrics(actor: Actor, **extra) -> dict:
    # Text-only provider transports expose no trustworthy token usage.
    return {"metrics_version": "m4b_v1", "school_id": effective_school_id(actor),
            "retrieval_executed": False, "raw_candidate_count": 0, "retrieval_count": 0,
            "top1_rerank": None, "gate_reason": None, "provider": None, "model_name": None,
            "input_tokens": None, "output_tokens": None, "total_tokens": None, **extra}


def _provider_metrics(metrics: dict, llm, mode: str) -> None:
    metrics.update(provider="mock" if isinstance(llm, MockLLMProvider) else mode,
                   model_name=inputs.safe_label(getattr(llm, "model", None)))


def _completed_metrics(actor: Actor, result: dict, started, **extra) -> dict:
    metrics = {**_new_metrics(actor), **result.get("_latency", {}), **extra}
    if not metrics.get("gate_reason") or result.get("reason_code") == "SOURCE_UNAVAILABLE":
        metrics["gate_reason"] = result.get("reason_code") or result.get("status")
    for key in ("embedding_model", "model_name", "rerank_model"):
        if key in metrics:
            metrics[key] = inputs.safe_label(metrics[key])
    metrics["total_ms"] = None if metrics.get("split") else max(0, int((clock.now()-started).total_seconds()*1000))
    return metrics


def conversation_view(item: Conversation, message_count: int | None = None) -> dict:
    return {
        "id": item.id,
        "scope": "project" if item.context_mode == "per_turn" else item.scope,
        "project_id": item.project_id,
        "context_mode": item.context_mode,
        "title": item.title,
        "created_at": iso(item.created_at),
        "last_message_at": iso(item.last_message_at),
        "message_count": message_count,
    }


def citation_view(citation: MessageCitation, db: Session | None = None, actor: Actor | None = None) -> dict:
    result = {
        "citation_id": citation.id,
        "citation_no": citation.citation_no,
        "title": citation.title_snapshot,
        "publisher": citation.publisher_snapshot,
        "version_no": citation.version_no_snapshot,
        "scope": citation.scope_snapshot,
    }
    if db is not None and actor is not None:
        projection = citation_source_projection(actor, db, citation)
        result.update({key: projection[key] for key in (
            "published_at", "effective_at", "state", "accessible", "usable", "reason", "source_ref")})
        if not projection["accessible"]:
            result["locator_text"] = ""
            return result
        locator = projection["locator"]
    else:
        locator = json.loads(citation.locator_snapshot or "{}")
    result["locator_text"] = knowledge.format_locator(locator, citation.title_snapshot)
    return result


def turn_message_view(db, message, context, citations):
    blocked = context is None
    feedback = db.scalar(select(Feedback).where(Feedback.message_id == message.id)) if not blocked else None
    return {
        "id": message.id, "role": message.role, "request_id": message.request_id,
        "content": "" if blocked else message.content, "answer_status": message.answer_status,
        "reason_code": message.reason_code, "created_at": iso(message.created_at),
        "citations": citations, "masked": blocked,
        **({"mask_reason": "SOURCE_UNAVAILABLE"} if blocked else {}),
        "feedback": {"rating": feedback.rating, "issue_type": feedback.issue_type,
                     "status": feedback.status} if feedback else None,
    }


def message_view(db: Session, message: Message, actor: Actor | None = None) -> dict:
    conversation = db.get(Conversation, message.conversation_id)
    if conversation and conversation.context_mode == "per_turn":
        if message.role == "user":
            return turn_message_view(db, message, {}, [])
        from app.conversations import assembly
        turn = db.scalar(select(ConversationTurn).where(ConversationTurn.assistant_message_id == message.id))
        context, citations, _ = assembly.project(db, actor, turn, message) if actor else (None, [], {})
        return turn_message_view(db, message, context, citations)
    citations = db.scalars(
        select(MessageCitation).where(MessageCitation.message_id == message.id).order_by(MessageCitation.citation_no)
    ).all()
    feedback = db.scalar(select(Feedback).where(Feedback.message_id == message.id))
    projected = [citation_view(c, db=db, actor=actor) for c in citations]
    # Extractive answers can repeat a withdrawn passage verbatim. Mask the
    # presentation without modifying the committed answer or its audit trail.
    blocked = any(item.get("accessible") is False for item in projected)
    if actor and message.answer_status == "answered" and not blocked:
        saved = inputs.json_object(message.query_snapshot_json)
        # A physical chunk deletion also cascades its citation. Keep enough
        # information to mask that answer and answers using uncited inputs.
        blocked = saved.get("_citation_count", len(citations)) != len(citations)
        cited = {citation.version_id for citation in citations}
        for version_id in saved.get("_input_version_ids", []):
            if version_id in cited:
                continue
            _, _, reason = historical_source(actor, db, version_id, scope=saved.get("scope"))
            if reason is not None:
                blocked = True
                break
    return {
        "id": message.id,
        "role": message.role,
        "request_id": message.request_id,
        "content": "" if blocked else message.content,
        "answer_status": message.answer_status,
        "reason_code": message.reason_code,
        **({"status": message.answer_status, "reason": message.reason_code or "",
            "config_summary": inputs.config_summary(message.config_snapshot_json)}
           if message.role == "assistant" else {}),
        "created_at": iso(message.created_at),
        "citations": projected,
        "feedback": (
            {"rating": feedback.rating, "issue_type": feedback.issue_type, "status": feedback.status}
            if feedback
            else None
        ),
    }


def list_conversations(actor: Actor, db: Session, scope: str | None = None, *, project_id: int | None = None) -> list[dict]:
    stmt = select(Conversation).where(
        Conversation.user_id == actor.user_id, Conversation.deleted_at.is_(None)
    )
    if project_id is None:
        stmt = stmt.where(Conversation.context_mode == "legacy")
    else:
        projects.owned_project(db, actor, project_id)
        stmt = stmt.where(Conversation.project_id == project_id)
    if scope == "project":
        stmt = stmt.where(Conversation.context_mode == "per_turn")
    elif scope:
        stmt = stmt.where(Conversation.context_mode == "legacy", Conversation.scope == scope)
    items = db.scalars(stmt.order_by(Conversation.last_message_at.desc())).all()
    return [conversation_view(i) for i in items]


def create_conversation(
    actor: Actor, db: Session, scope: str, title: str | None, *,
    project_id: int | None = None, context_mode: str = "legacy", key: str | None = None,
) -> dict:
    if scope not in SCOPES and not (scope == "project" and context_mode == "per_turn"):
        raise invalid("未知的会话范围")
    if context_mode not in ("legacy", "per_turn") or (project_id is not None) != (context_mode == "per_turn"):
        raise invalid("显式项目与 per_turn 模式必须同时提供")
    title = (title or "新会话")[:160]
    action = "conversation.create"
    data = {"scope": scope, "title": title, "context_mode": context_mode}
    with projects.write_transaction(db, actor):
        record = db.get(MutationRecord, (actor.user_id, action, key)) if key else None
        if record is None and context_mode == "per_turn" and scope != "project":
            raise invalid("逐轮会话必须指定 project 范围")
        project = (projects.owned_project(db, actor, project_id, lock=True) if project_id is not None
                   else projects.default_project(db, actor))
        target = f"project:{project.id}"
        if record is not None:
            fingerprint = idempotency._fingerprint(data, target)
            if context_mode == "per_turn":
                for alias in SCOPES:
                    old = idempotency._fingerprint({**data, "scope": alias}, target)
                    if old == record.request_hash:
                        fingerprint = old
                        break
            receipt = idempotency._judge_existing(record, fingerprint)
            conversation = _owned(actor, db, receipt.result["id"], project.id)
            if conversation.context_mode != context_mode:
                raise not_found()
            return conversation_view(conversation, 0)
        idempotency.claim(db, key, actor.user_id, action, data, target=target)
        conversation = Conversation(
            user_id=actor.user_id, scope=scope, title=title, project_id=project.id, context_mode=context_mode,
        )
        db.add(conversation)
        db.flush()
        result = conversation_view(conversation, 0)
        idempotency.finish(db, key, actor.user_id, action, data, result, target=target)
        return result


def get_conversation(actor: Actor, db: Session, conversation_id: int, *, project_id: int | None = None) -> dict:
    conversation = _owned(actor, db, conversation_id, project_id)
    messages = db.scalars(
        select(Message).where(Message.conversation_id == conversation.id, Message.role.in_(("user", "assistant")),
                              Message.reason_code != "rag_pending").order_by(Message.id)
    ).all()
    snapshot = None
    if messages and conversation.context_mode == "legacy":
        last = [m for m in messages if m.role == "assistant" and m.query_snapshot_json]
        if last:
            saved = inputs.json_object(last[-1].query_snapshot_json)
            snapshot = {key: saved[key] for key in (
                "scope", "resolved_at", "requires_condition", "has_restricted_versions",
                "school_kb_unavailable", "generated_from", "date",
            ) if key in saved and type(saved[key]) in (str, bool)}
            if conversation.scope in knowledge.SCOPES and isinstance(saved.get("usable_version_ids"), list):
                allowed = knowledge.resolve_access(actor, db, conversation.scope)["versions"]
                versions = [v for v in allowed if v["applies"] and v["id"] in saved["usable_version_ids"]]
                snapshot.update(versions=versions, usable_version_ids=[v["id"] for v in versions], blocked=[])
    return {"conversation": conversation_view(conversation), "messages": [message_view(db, m, actor=actor) for m in messages], "snapshot": snapshot}


def rename_conversation(
    actor: Actor, db: Session, conversation_id: int, title: str, *, project_id: int | None = None,
) -> dict:
    conversation = _owned(actor, db, conversation_id, project_id)
    if not title.strip():
        raise invalid("标题不能为空")
    conversation.title = title.strip()[:160]
    db.commit()
    return conversation_view(conversation)


def delete_conversation(actor: Actor, db: Session, conversation_id: int, *, project_id: int | None = None) -> dict:
    from app.projects import revocation
    with projects.write_transaction(db, actor) as live:
        revocation.lock_catalog(db)
        conversation = _owned(live, db, conversation_id, project_id)
        revocation.revoke(db, conversations=[conversation.id])
        conversation.deleted_at = clock.now().replace(tzinfo=None)
        audit(db, live.user_id, "conversation.deleted", "conversation", conversation.id)
    return {"ok": True}


def send_message(
    actor: Actor, db: Session, conversation_id: int, content: str, client_request_id: str
) -> dict:
    conversation = require_legacy_conversation(actor, db, conversation_id)
    text = (content or "").strip()
    if not text:
        raise invalid("请输入问题")
    if len(text) > MAX_CONTENT:
        raise invalid(f"问题长度不能超过 {MAX_CONTENT} 字")

    existing = db.scalar(
        select(Message).where(
            Message.conversation_id == conversation.id,
            Message.request_id == client_request_id,
            Message.role == "assistant",
        )
    )
    if existing is not None:
        return {"user": None, "assistant": message_view(db, existing, actor=actor), "replayed": True}

    user_message = Message(
        conversation_id=conversation_id,
        request_id=client_request_id,
        role="user",
        content=text,
    )
    db.add(user_message)
    if conversation.title in {"新会话", ""}:
        conversation.title = text[:30]
    conversation.last_message_at = clock.now().replace(tzinfo=None)
    scope = conversation.scope
    db.commit()
    user_message_id = user_message.id

    started = clock.now()
    try:
        result, snapshot, evidence = _answer(actor, db, conversation, text)
    except Exception as exc:
        result = {
            "status": "refused" if isinstance(exc, AppError) and exc.code == "SOURCE_UNAVAILABLE" else "error",
            "answer": "", "citation_ids": [],
            "reason_code": exc.code if isinstance(exc, AppError) else "GENERATION_ERROR",
        }
        result["_latency"] = getattr(exc, "_rag_metrics", _new_metrics(actor))
        snapshot = getattr(exc, "_rag_snapshot", {})
        evidence = getattr(exc, "_rag_evidence", [])
        if snapshot.get("_config"):
            result["_config"] = snapshot["_config"]
    else:
        if _generation_hook is not None:
            _generation_hook()

    assistant, inserted = _insert_assistant_if_absent(
        actor, db, conversation_id, client_request_id,
        result=result, snapshot=snapshot, evidence=evidence, scope=scope, started=started,
    )
    return {
        "user": message_view(db, db.get(Message, user_message_id), actor=actor) if inserted else None,
        "assistant": message_view(db, assistant, actor=actor),
        "replayed": not inserted,
    }


def cancel_message(actor: Actor, db: Session, conversation_id: int, request_id: str) -> dict:
    conversation = require_legacy_conversation(actor, db, conversation_id)
    if not isinstance(request_id, str) or not 4 <= len(request_id) <= 64:
        raise invalid("request_id 长度必须为 4–64")
    scope = conversation.scope
    metrics = _new_metrics(actor, gate_reason="USER_CANCELLED")
    mode = db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id == actor.user_id))
    if scope == "campus" and mode is not None and mode.mode == "local_gateway":
        metrics.update(split=True, total_ms=None, provider="local_gateway", model_name=inputs.safe_label(mode.model_name))
    assistant, inserted = _insert_assistant_if_absent(
        actor, db, conversation_id, request_id,
        result={"status": "cancelled", "reason_code": "USER_CANCELLED", "answer": "", "citation_ids": [], "_latency": metrics},
        snapshot={}, evidence=[], scope=scope, started=clock.now(),
    )
    return {"user": None, "assistant": message_view(db, assistant, actor=actor), "replayed": not inserted}


def _insert_assistant_if_absent(
    actor: Actor, db: Session, conversation_id: int, request_id: str,
    *, result: dict, snapshot: dict, evidence: list[dict], scope: str, started, _in_tx: bool = False,
) -> tuple[Message, bool]:
    if db.get_bind().dialect.name not in ("sqlite", "postgresql"):
        raise RuntimeError(
            "B12-1 的问答写事务原语仅实现 SQLite；"
            "非 SQLite 后端需要另写并发原语（MySQL 8 未实现）"
        )
    for attempt in range(1 if _in_tx else 5):
        try:
            if not _in_tx:
                db.rollback()
                db_locks.begin_write_tx(db)
            live, conversation, profile = inputs.fresh_context(actor, db, conversation_id, lock=True)
            inputs.require_current_workspace(snapshot, profile)
            existing = _request_assistant(db, conversation_id, request_id)
            if existing is not None:
                db.commit()
                return existing, False
            db_locks.lock_versions_for_share(db, [item["version_id"] for item in evidence])
            live_chunk_ids = set(db.scalars(select(DocumentChunk.id).where(
                DocumentChunk.id.in_([item["chunk_id"] for item in evidence])
            )).all())
            candidate = dict(result)
            numbers = list(result.get("citation_ids") or [])
            valid_inputs = (conversation.scope == scope and snapshot.get("_profile", profile) == profile
                            and inputs.validate_inputs(live, db, scope, evidence))
            if not valid_inputs:
                candidate.update(status="refused", reason_code="SOURCE_UNAVAILABLE", answer="", citation_ids=[])
                numbers = []
            if candidate.get("status") != "answered":
                numbers = []
            stored_query = {k: v for k, v in snapshot.items()
                            if not k.startswith("_") or k == "_input_order_sha256"}
            if candidate["status"] == "answered" and evidence:
                stored_query["_input_version_ids"] = list(dict.fromkeys(item["version_id"] for item in evidence))
                stored_query["_citation_count"] = len(numbers)
            selected = {f"S{number}" for number in numbers}
            now = clock.now().replace(tzinfo=None)
            statement = sql_text(
                    "INSERT INTO message (conversation_id, request_id, role, content, answer_status, "
                    "reason_code, query_snapshot_json, config_snapshot_json, latency_json, created_at) "
                    "SELECT :conversation_id, :request_id, 'assistant', :content, :answer_status, "
                    ":reason_code, :query_snapshot_json, :config_snapshot_json, :latency_json, :created_at "
                    "WHERE NOT EXISTS (SELECT 1 FROM message WHERE conversation_id = :conversation_id "
                    "AND request_id = :request_id AND role = 'assistant')"
                    + (" ON CONFLICT (conversation_id, request_id) WHERE role = 'assistant' DO NOTHING"
                       if db.get_bind().dialect.name == "postgresql" else "")
                )
            if db.get_bind().dialect.name == "postgresql":
                # psycopg3 同一 bind 在 SELECT 与 VARCHAR 比较中须显式同型；
                # timestamp 亦用原生 datetime，避免 SELECT 参数推断为 text。
                statement = statement.bindparams(*(
                    bindparam(name, type_=Message.__table__.c[name].type)
                    for name in ("conversation_id", "request_id", "content", "answer_status",
                                 "reason_code", "query_snapshot_json", "config_snapshot_json",
                                 "latency_json", "created_at")
                ))
            inserted = db.execute(
                statement,
                {
                    "conversation_id": conversation_id, "request_id": request_id,
                    "content": candidate["answer"], "answer_status": candidate["status"],
                    "reason_code": candidate.get("reason_code", ""),
                    "query_snapshot_json": json.dumps(stored_query, ensure_ascii=False, default=str),
                    "config_snapshot_json": json.dumps(result.get("_config") or snapshot.get("_config") or
                        inputs.config_snapshot(scope, result.get("_latency", {})), ensure_ascii=False),
                    "latency_json": json.dumps(_completed_metrics(live, candidate, started), ensure_ascii=False),
                    "created_at": now if db.get_bind().dialect.name == "postgresql" else now.isoformat(sep=" "),
                },
            ).rowcount == 1
            assistant = db.scalar(select(Message).where(
                Message.conversation_id == conversation_id,
                Message.request_id == request_id,
                Message.role == "assistant",
            ))
            if inserted:
                for number in numbers:
                    item = evidence[number - 1]
                    chunk = db.get(DocumentChunk, item["chunk_id"])
                    version = db.get(DocumentVersion, item["version_id"])
                    document = db.get(Document, version.document_id)
                    locator = json.loads(chunk.locator_json or "{}")
                    if chunk.section_id:
                        locator["section_id"] = chunk.section_id
                    db.add(MessageCitation(
                        message_id=assistant.id, citation_no=number,
                        chunk_id=item["chunk_id"], version_id=item["version_id"],
                        quote_snapshot=chunk.content,
                        locator_snapshot=json.dumps(locator, ensure_ascii=False),
                        title_snapshot=document.title, publisher_snapshot=version.publisher,
                        version_no_snapshot=version.version_no, scope_snapshot=document.scope,
                    ))
                for item in evidence:
                    if item["chunk_id"] not in live_chunk_ids:
                        continue
                    db.add(RetrievalRecord(
                        message_id=assistant.id, chunk_id=item["chunk_id"], build_id=item["build_id"],
                        rank=item["rank"], raw_distance=item["raw_distance"],
                        selected=item["source_id"] in selected,
                    ))
                db.execute(
                    sql_text("UPDATE conversation SET last_message_at = :now WHERE id = :conversation_id"),
                    {"now": now if db.get_bind().dialect.name == "postgresql" else now.isoformat(sep=" "),
                     "conversation_id": conversation_id},
                )
            db.commit()
            return assistant, inserted
        except IntegrityError:
            db.rollback()
            if _in_tx:
                raise
            assistant = db.scalar(select(Message).where(
                Message.conversation_id == conversation_id,
                Message.request_id == request_id,
                Message.role == "assistant",
            ))
            if assistant is None:
                raise
            return assistant, False
        except OperationalError as exc:
            db.rollback()
            if _in_tx or not db_locks.is_lock_contention(exc) or attempt == 4:
                raise
            time.sleep(0.05 * (attempt + 1))
        except Exception:
            db.rollback()
            raise


def _answer(actor: Actor, db: Session, conversation: Conversation, text: str):
    metrics = _new_metrics(actor)
    try:
        return _answer_with_metrics(actor, db, conversation, text, metrics)
    except Exception as exc:
        # Preserve retrieval work when provider setup or generation fails.
        metrics.update(getattr(exc, "_rag_metrics", {}))
        exc._rag_metrics = metrics
        db.rollback()
        raise


def _answer_with_metrics(actor: Actor, db: Session, conversation: Conversation, text: str, metrics: dict):
    conversation_id = conversation.id
    actor, conversation, frozen_profile = inputs.fresh_context(actor, db, conversation_id)
    scope = conversation.scope
    def finish(result, snapshot, evidence):
        snapshot.setdefault("_profile", frozen_profile)
        snapshot.setdefault("_config", inputs.config_snapshot(scope, metrics))
        result["_config"] = snapshot["_config"]
        result["_latency"] = metrics
        if not metrics.get("gate_reason"):
            metrics["gate_reason"] = result.get("reason_code")
        db.rollback()
        return result, snapshot, evidence
    if scope == "study":
        from app.study.summary import study_summary

        today = clock.local_date()
        summary = study_summary(actor, db, today.replace(day=1), today)
        totals = summary["totals"]
        answer = (
            f"本月已完成 {totals['tasks_done']} 个任务，累计专注 {totals['focus_seconds'] // 60} 分钟，"
            f"完整番茄 {totals['full_pomodoros']} 个，打卡 {totals['checkin_days']} 天。\n\n"
            "这些数字分别来自任务完成事件、专注区间和打卡记录，不会互相补造。"
        )
        snapshot = {"scope": scope, "generated_from": "study_summary", "date": today.isoformat()}
        return finish({"status": "answered", "answer": answer, "citation_ids": [], "reason_code": "STUDY_SUMMARY"}, snapshot, [])

    user_llm = db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id == actor.user_id))
    if user_llm is not None and user_llm.mode == "local_gateway":
        return finish({"status": "refused", "answer": "本机网关模式需配合新版桌面端分体协议使用，当前环境暂不可用",
                "citation_ids": [], "reason_code": "LOCAL_GATEWAY_REQUIRES_DESKTOP"}, {}, [])
    result, snapshot, evidence = _retrieval_inputs(actor, db, scope, text, metrics)
    if result is not None:
        return finish(result, snapshot, [])
    evidence = inputs.freeze_evidence(db, evidence)
    llm_override = _generation_provider(user_llm)
    _provider_metrics(metrics, llm_override, user_llm.mode if user_llm else settings.model_provider)
    snapshot["_profile"] = frozen_profile
    snapshot["_config"] = inputs.config_snapshot(scope, metrics,
        provider=metrics["provider"], model=metrics["model_name"])
    snapshot["_input_order_sha256"] = inputs.digest(evidence)
    # Build prompts while inputs are frozen. No ORM or provider settings reads
    # are allowed after this rollback, until the short commit transaction.
    prompts = build_prompts(text, evidence)
    db.rollback()
    try:
        result = validate_citations(build_answer(text, evidence, scope, llm_override=llm_override, prompts=prompts), evidence)
    except Exception as exc:
        exc._rag_snapshot, exc._rag_evidence = snapshot, evidence
        raise
    return finish(result, snapshot, evidence)


def _request_assistant(db, conversation_id, request_id):
    return db.scalar(select(Message).where(Message.conversation_id == conversation_id,
        Message.request_id == request_id, Message.role == "assistant"))


def _split_owned(actor, db, conversation_id):
    conversation = require_legacy_conversation(actor, db, conversation_id)
    if conversation.scope != "campus":
        raise AppError("SPLIT_PROTOCOL_SCOPE_FORBIDDEN", "该范围不允许分体协议", 403)
    mode = db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id == actor.user_id))
    if mode is None or mode.mode != "local_gateway":
        raise AppError("LOCAL_GATEWAY_NOT_ENABLED", "未启用本机网关", 409)
    return conversation


def _generation_provider(user_llm):
    if user_llm and user_llm.mode == "mock":
        return MockLLMProvider()
    if user_llm and user_llm.mode == "byok":
        return OpenAICompatibleLLMProvider(
            base_url=user_llm.base_url,
            api_key=decrypt_secret(user_llm.api_key_ciphertext, user_llm.api_key_nonce, user_llm.key_version),
            model=user_llm.model_name, timeout=settings.llm_timeout_seconds)
    return get_llm()


def _retrieval_inputs(actor, db, scope, text, metrics):
    def stopped(result):
        if not metrics.get("gate_reason"):
            metrics["gate_reason"] = result["reason_code"]
        result["_latency"] = metrics
        return result, snapshot, []

    snapshot = knowledge.resolve_access(actor, db, scope)
    if snapshot.get("school_kb_unavailable"):
        return stopped({"status": "refused", "answer": "你所在学校暂未开通校园知识库",
                "citation_ids": [], "reason_code": "SCHOOL_KB_UNAVAILABLE"})
    usable = snapshot["usable_version_ids"]

    if not usable:
        if snapshot["requires_condition"]:
            message = (
                "要判断这条内容是否适用于你，需要先确认你的年级和院系。"
                "已发布资料按适用对象分别维护，请补充后再提问。"
            )
            return stopped({"status": "clarify", "answer": message, "citation_ids": [], "reason_code": "MISSING_SCOPE_CONDITION"})
        if scope == "personal":
            message = "你的学习资料库里还没有可用文件。请先在「学习资料」上传，再针对文件提问。"
            reason = "NO_PERSONAL_DOCUMENT"
        else:
            message = "已发布的校园资料中没有覆盖这个问题的内容，我不会根据常识推测学校规定。"
            reason = "NO_PUBLISHED_SOURCE"
        return stopped({"status": "refused", "answer": message, "citation_ids": [], "reason_code": reason})

    metrics["retrieval_executed"] = True
    evidence = retrieval.retrieve(db, text, usable)
    metrics.update(getattr(evidence, "metrics", {}))
    if not hasattr(evidence, "metrics"):
        metrics.update(raw_candidate_count=len(evidence), retrieval_count=len(evidence))
    if not evidence:
        return stopped({
            "status": "refused",
            "answer": "当前可用资料中没有找到能支持回答的片段。",
            "citation_ids": [],
            "reason_code": "NO_EVIDENCE",
        })

    for key in ("embedding_model", "rerank_model"):
        if key in metrics:
            metrics[key] = inputs.safe_label(metrics[key])
    return None, snapshot, evidence


def prepare_retrieval(actor, db, conversation_id, content, client_request_id):
    _split_owned(actor, db, conversation_id)
    actor, _, frozen_profile = inputs.fresh_context(actor, db, conversation_id)
    content = content.strip()
    if not content or len(content) > MAX_CONTENT or not 4 <= len(client_request_id) <= 64:
        raise invalid("问题或请求编号无效")
    existing = _request_assistant(db, conversation_id, client_request_id)
    if existing:
        return {"status": "replayed", "replayed": True, "assistant": message_view(db, existing, actor=actor), "retrieval_ticket": None}
    metrics = _new_metrics(actor, split=True, total_ms=None)
    started = clock.now()
    snapshot = {}
    try:
        result, snapshot, evidence = _retrieval_inputs(actor, db, "campus", content, metrics)
        evidence = inputs.freeze_evidence(db, evidence)
        mode = db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id == actor.user_id))
        snapshot.update(_profile=frozen_profile, _request_id=client_request_id,
                        _conversation_id=conversation_id, _input_order_sha256=inputs.digest(evidence))
        snapshot["_config"] = inputs.config_snapshot("campus", metrics,
            provider="local_gateway" if evidence else None, model=mode.model_name if evidence and mode else None)
        snapshot["_evidence"] = inputs.pending_references(evidence)
        snapshot["_references_sha256"] = inputs.digest(snapshot["_evidence"])
        issued = None if result else tickets.issue(
            actor.user_id, conversation_id, client_request_id, content, snapshot["_evidence"])
    except Exception as exc:
        metrics.update(getattr(exc, "_rag_metrics", {}))
        metrics["gate_reason"] = exc.code if isinstance(exc, AppError) else "GENERATION_ERROR"
        db.rollback()
        if db.scalar(select(Message.id).where(Message.conversation_id == conversation_id,
                Message.request_id == client_request_id, Message.role == "user")) is None:
            db.add(Message(conversation_id=conversation_id, request_id=client_request_id, role="user", content=content))
            db.commit()
        unavailable = metrics["gate_reason"] == "SOURCE_UNAVAILABLE"
        assistant, inserted = _insert_assistant_if_absent(
            actor, db, conversation_id, client_request_id,
            result={"status": "refused" if unavailable else "error", "answer": "", "citation_ids": [],
                    "reason_code": metrics["gate_reason"], "_latency": metrics},
            snapshot=snapshot, evidence=[], scope="campus", started=started)
        if not unavailable:
            raise
        return {"status": assistant.answer_status, "replayed": not inserted,
                "assistant": message_view(db, assistant, actor=actor), "retrieval_ticket": None}
    if result:
        user = Message(conversation_id=conversation_id, request_id=client_request_id, role="user", content=content)
        db.add(user)
        db.commit()
        assistant, inserted = _insert_assistant_if_absent(
            actor, db, conversation_id, client_request_id, result=result,
            snapshot=snapshot, evidence=[], scope="campus", started=started)
        return {"status": assistant.answer_status, "replayed": not inserted,
                "assistant": message_view(db, assistant, actor=actor), "retrieval_ticket": None}
    token, payload = issued
    system, user = build_prompts(content, evidence)
    db.rollback()
    try:
        db_locks.begin_write_tx(db)
        live, _, current = inputs.fresh_context(actor, db, conversation_id, lock=True)
        inputs.require_current_workspace(snapshot, current)
        _split_owned(live, db, conversation_id)
        existing = _request_assistant(db, conversation_id, client_request_id)
        if existing is not None:
            view = message_view(db, existing, actor=live)
            db.rollback()
            return {"status": "replayed", "replayed": True, "assistant": view, "retrieval_ticket": None}
        db_locks.lock_versions_for_share(db, [item["version_id"] for item in evidence])
        if current != frozen_profile or not inputs.validate_inputs(live, db, "campus", evidence):
            db.add(Message(conversation_id=conversation_id, request_id=client_request_id, role="user", content=content))
            assistant, inserted = _insert_assistant_if_absent(
                live, db, conversation_id, client_request_id,
                result={"status": "refused", "reason_code": "SOURCE_UNAVAILABLE", "answer": "",
                        "citation_ids": [], "_latency": metrics}, snapshot=snapshot,
                evidence=evidence, scope="campus", started=started, _in_tx=True)
            return {"status": assistant.answer_status, "replayed": not inserted,
                    "assistant": message_view(db, assistant, actor=live), "retrieval_ticket": None}
        # A short-lived server-only staging row retains the question, never the external ticket.
        # Commit atomically turns it into the user message after claiming the ticket jti.
        db.execute(delete(Message).where(Message.conversation_id == conversation_id,
            Message.role == "rag_pending", Message.created_at < clock.now().replace(tzinfo=None)-timedelta(seconds=300)))
        db.add(Message(conversation_id=conversation_id, request_id=payload["jti"], role="rag_pending", content=content,
                       latency_json=json.dumps(metrics, ensure_ascii=False),
                       query_snapshot_json=json.dumps(snapshot, ensure_ascii=False),
                       config_snapshot_json=json.dumps(snapshot["_config"], ensure_ascii=False)))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"status": "ready", "replayed": False, "client_request_id": client_request_id,
            "retrieval_ticket": token, "expires_at": payload["exp"], "system_prompt": system,
            "user_prompt": user, "evidence": [{k: v for k, v in item.items() if not k.startswith("_")}
                                                for item in evidence]}


def commit_local_answer(actor, db, conversation_id, retrieval_ticket, answer_text):
    _split_owned(actor, db, conversation_id)
    payload = tickets.verify(retrieval_ticket, actor.user_id, conversation_id)
    if not answer_text or len(answer_text) > 4000:
        raise invalid("回答长度必须为 1–4000")
    for attempt in range(5):
        try:
            db.rollback()
            db_locks.begin_write_tx(db)
            _, _, current = inputs.fresh_context(actor, db, conversation_id, lock=True)
            _split_owned(actor, db, conversation_id)
            payload = tickets.verify(retrieval_ticket, actor.user_id, conversation_id)
            if db.get(RetrievalTicketUse, payload["jti"]) is not None:
                raise AppError("TICKET_REPLAYED", "票据已使用", 409)
            pending = db.scalar(select(Message).where(Message.conversation_id == conversation_id,
                Message.request_id == payload["jti"], Message.role == "rag_pending").execution_options(populate_existing=True))
            if pending is None or hashlib.sha256(pending.content.encode()).hexdigest() != payload["q_sha256"]:
                raise AppError("TICKET_INVALID", "检索票据无效", 403)
            snapshot = json.loads(pending.query_snapshot_json or "{}")
            evidence = snapshot.pop("_evidence", [])
            config = json.loads(pending.config_snapshot_json or "{}")
            if (not isinstance(snapshot.get("_profile"), dict)
                    or snapshot["_profile"].get("user_id") != actor.user_id
                    or snapshot["_profile"].get("session_id") != actor.session_id
                    or config != snapshot.get("_config")
                    or snapshot.get("_request_id") != payload["req_id"]
                    or snapshot.get("_conversation_id") != conversation_id
                    or snapshot.get("_references_sha256") != inputs.digest(evidence)
                    or tickets.evidence_claims(evidence) != payload["ev"]):
                raise AppError("TICKET_INVALID", "检索票据无效", 403)
            inputs.require_current_workspace(snapshot, current)
            result = result_from_text(answer_text, evidence)
            if result["status"] == "error":
                raise invalid("回答引用编号无效", result["reason_code"])
            db.add(RetrievalTicketUse(jti=payload["jti"], user_id=actor.user_id,
                conversation_id=conversation_id, request_id=payload["req_id"],
                expires_at=datetime.fromtimestamp(payload["exp"], timezone.utc).replace(tzinfo=None),
                used_at=clock.now().replace(tzinfo=None)))
            metrics = {**_new_metrics(actor), **json.loads(pending.latency_json or "{}"),
                       "split": True, "total_ms": None, "provider": "local_gateway",
                       "model_name": config.get("model_name")}
            db.delete(pending)
            existing = _request_assistant(db, conversation_id, payload["req_id"])
            if existing is not None:
                db.commit()
                return {"user": None, "assistant": message_view(db, existing, actor=actor), "replayed": True}
            user = Message(conversation_id=conversation_id, request_id=payload["req_id"],
                           role="user", content=pending.content)
            db.add(user)
            db.flush()
            candidate = {**result, "_latency": metrics, "_config": config}
            assistant, inserted = _insert_assistant_if_absent(
                actor, db, conversation_id, payload["req_id"], result=candidate,
                snapshot=snapshot, evidence=evidence, scope="campus", started=clock.now(), _in_tx=True)
            return {"user": message_view(db, user, actor=actor) if inserted else None,
                    "assistant": message_view(db, assistant, actor=actor), "replayed": not inserted}
        except OperationalError as exc:
            db.rollback()
            if not db_locks.is_lock_contention(exc) or attempt == 4:
                raise
            time.sleep(.05 * (attempt + 1))
        except IntegrityError:
            db.rollback()
            if db.get(RetrievalTicketUse, payload["jti"]) is not None:
                raise AppError("TICKET_REPLAYED", "票据已使用", 409) from None
            raise
        except Exception:
            db.rollback()
            raise


def _sse(name, payload):
    return f"event: {name}\ndata: {json.dumps(payload,ensure_ascii=False,default=str)}\n\n"


def stream_message(actor, db, conversation_id, content, client_request_id):
    conversation = require_legacy_conversation(actor, db, conversation_id)
    scope = conversation.scope
    db.rollback()
    def events():
        started = clock.now()
        tick = time.perf_counter()
        metrics = _new_metrics(actor, stream=True, retrieval_ms=None, rerank_ms=None, ttft_ms=None)
        try:
            live, current_conversation, frozen_profile = inputs.fresh_context(actor, db, conversation_id)
        except AppError as exc:
            db.rollback()
            yield _sse("error", {"code": exc.code, "clear_draft": True, "request_id": client_request_id})
            return
        existing = _request_assistant(db, conversation_id, client_request_id)
        if existing:
            view = message_view(db, existing, actor=live)
            db.rollback()
            yield _sse("done", {"replayed": True, "assistant": view, "ttft_ms": 0})
            return
        evidence, snapshot = [], {}
        result = {"status": "error", "answer": "", "citation_ids": [], "reason_code": "GENERATION_ERROR"}
        upstream_error = False
        try:
            db.add(Message(conversation_id=conversation_id, request_id=client_request_id,
                           role="user", content=content.strip()))
            db.commit()
            yield _sse("stage", {"stage": "retrieving"})
            mode = db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id == actor.user_id))
            if scope == "study" or (mode and mode.mode == "local_gateway"):
                result, snapshot, evidence = _answer(actor, db, current_conversation, content)
                metrics.update(result.get("_latency", {}))
            else:
                result, snapshot, evidence = _retrieval_inputs(live, db, scope, content, metrics)
                evidence = inputs.freeze_evidence(db, evidence)
                snapshot.update(_profile=frozen_profile, _input_order_sha256=inputs.digest(evidence))
            llm = None
            if result is None:
                llm = _generation_provider(mode)
                _provider_metrics(metrics, llm, mode.mode if mode else settings.model_provider)
                snapshot["_config"] = inputs.config_snapshot(scope, metrics,
                    provider=metrics["provider"], model=metrics["model_name"])
                system, user_prompt = build_prompts(content, evidence)
            else:
                snapshot.setdefault("_config", inputs.config_snapshot(scope, metrics))
            db.rollback()
            yield _sse("stage", {"stage": "reranking"})
            yield _sse("sources", {"sources": [
                {"citation_no": n, "title": item["title"], "publisher": item["publisher"],
                 "version_no": item["version_no"],
                 "locator_text": knowledge.format_locator(item["locator"], item["title"]),
                 "scope": item["scope"], "section_id": item.get("section_id")}
                for n, item in enumerate(evidence, 1)]})
            if result is None:
                yield _sse("stage", {"stage": "generating"})
                if isinstance(llm, MockLLMProvider):
                    answer = build_answer(content, evidence, scope, llm_override=llm)["answer"]
                    stream = llm.generate_stream(system, answer)
                else:
                    stream = llm.generate_stream(system, user_prompt)
                pieces = []
                for piece in stream:
                    if not pieces:
                        metrics["ttft_ms"] = int((time.perf_counter() - tick) * 1000)
                    pieces.append(piece)
                    yield _sse("delta", {"text": piece})
                result = result_from_text("".join(pieces), evidence)
                if _generation_hook is not None:
                    _generation_hook()
        except GeneratorExit:
            _insert_assistant_if_absent(actor, db, conversation_id, client_request_id,
                result={"status": "cancelled", "answer": "", "citation_ids": [],
                        "reason_code": "USER_CANCELLED", "_latency": metrics,
                        "_config": snapshot.get("_config")},
                snapshot={}, evidence=[], scope=scope, started=started)
            return
        except Exception as exc:
            metrics.update(getattr(exc, "_rag_metrics", {}))
            upstream_error = True
            reason = exc.code if isinstance(exc, AppError) else "GENERATION_ERROR"
            result = {"status": "refused" if reason == "SOURCE_UNAVAILABLE" else "error",
                      "answer": "", "citation_ids": [], "reason_code": reason}
        result["_latency"] = metrics
        result["_config"] = snapshot.get("_config")
        try:
            assistant, inserted = _insert_assistant_if_absent(
                actor, db, conversation_id, client_request_id,
                result=result, snapshot=snapshot, evidence=evidence, scope=scope, started=started)
            view = message_view(db, assistant, actor=live)
            db.rollback()
        except Exception:
            db.rollback()
            yield _sse("error", {"code": "GENERATION_ERROR", "message": "回答保存暂时不可用",
                                 "clear_draft": True, "request_id": client_request_id})
            return
        if view["reason_code"] == "SOURCE_UNAVAILABLE":
            yield _sse("revoked", {"reason_code": "SOURCE_UNAVAILABLE", "clear_draft": True,
                "message": "引用资料在生成期间已失效，该回答已拦截。"})
        elif upstream_error and inserted:
            yield _sse("error", {"code": view["reason_code"], "message": "回答生成暂时不可用",
                                 "clear_draft": True})
        yield _sse("done", {"replayed": not inserted, "assistant": view,
                            "clear_draft": view["status"] != "answered", "ttft_ms": metrics["ttft_ms"]})
    return events()


def submit_feedback(
    actor: Actor, db: Session, message_id: int, rating: str, issue_type: str, comment: str,
    *, project_id: int | None = None,
) -> dict:
    db_locks.enter_user_write_tx(db, actor.user_id)
    if actor.session_id:
        actor = inputs.fresh_actor(actor, db, lock=True)
    message = db.get(Message, message_id, populate_existing=True) if 0 < message_id < 2**31 else None
    if message is None:
        raise not_found("消息不存在")
    conversation = _owned(actor, db, message.conversation_id, project_id)
    if conversation.context_mode == "per_turn" and message_view(db, message, actor).get("masked"):
        raise not_found()
    if message.role != 'assistant' or message.answer_status == 'rag_pending' or message.reason_code == 'rag_pending':
        raise not_found("消息不存在")
    if rating not in {"up", "down"}:
        raise invalid("评价只能为 up 或 down")
    existing = db.scalar(
        select(Feedback).where(Feedback.message_id == message_id, Feedback.user_id == actor.user_id)
    )
    if existing is not None:
        if existing.rating == rating:
            return {"ok": True, "feedback": {"id": existing.id, "rating": existing.rating, "status": existing.status}}
        raise conflict("该回答已提交过反馈", "FEEDBACK_EXISTS")
    record = Feedback(
        message_id=message_id,
        user_id=actor.user_id,
        rating=rating,
        issue_type=issue_type if issue_type in {"incorrect", "outdated", "irrelevant", "other"} else "",
        comment=(comment or "")[:1000],
    )
    db.add(record)
    db.commit()
    return {"ok": True, "feedback": {"id": record.id, "rating": record.rating, "status": record.status}}


def _owned(
    actor: Actor, db: Session, conversation_id: int, project_id: int | None = None, *, legacy_entry: bool = False,
) -> Conversation:
    conversation = db.get(Conversation, conversation_id, populate_existing=True) if 0 < conversation_id < 2**31 else None
    if (conversation is None or conversation.user_id != actor.user_id or conversation.deleted_at is not None
            or project_id is not None and conversation.project_id != project_id
            or conversation.context_mode == "per_turn" and project_id is None and not legacy_entry):
        raise not_found("会话不存在或已不可访问")
    if project_id is not None:
        projects.owned_project(db, actor, project_id)
    return conversation


def require_legacy_conversation(
    actor: Actor, db: Session, conversation_id: int, project_id: int | None = None,
) -> Conversation:
    conversation = _owned(actor, db, conversation_id, project_id, legacy_entry=True)
    inputs.require_legacy_context(conversation)
    return conversation
