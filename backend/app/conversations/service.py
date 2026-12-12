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

from app.auth.service import Actor, effective_school_id
from app.core import db_locks
from app.core.clock import clock, iso
from app.core.config import settings
from app.core.crypto import decrypt_secret
from app.core.errors import AppError, conflict, invalid, not_found
from app.db.models import (
    Conversation,
    Feedback,
    Message,
    MessageCitation,
    RetrievalRecord,
    UserLlmSetting,
    RetrievalTicketUse,
    DocumentChunk,
    DocumentVersion,
)
from app.knowledge import service as knowledge
from app.knowledge.sources import build_source_ref, unlinked_source_ref
from app.rag import retrieval
from app.rag.answering import MockLLMProvider, OpenAICompatibleLLMProvider, build_answer, validate_citations
from app.rag.answering import build_prompts, result_from_text, get_llm
from app.rag import tickets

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
                   model_name=getattr(llm, "model", None))


def _completed_metrics(actor: Actor, result: dict, started, **extra) -> dict:
    metrics = {**_new_metrics(actor), **result.get("_latency", {}), **extra}
    if not metrics.get("gate_reason") or result.get("reason_code") == "SOURCE_UNAVAILABLE":
        metrics["gate_reason"] = result.get("reason_code") or result.get("status")
    metrics["total_ms"] = None if metrics.get("split") else max(0, int((clock.now()-started).total_seconds()*1000))
    return metrics


def conversation_view(item: Conversation, message_count: int | None = None) -> dict:
    return {
        "id": item.id,
        "scope": item.scope,
        "title": item.title,
        "created_at": iso(item.created_at),
        "last_message_at": iso(item.last_message_at),
        "message_count": message_count,
    }


def citation_view(citation: MessageCitation, db: Session | None = None, actor: Actor | None = None) -> dict:
    locator = json.loads(citation.locator_snapshot or "{}")
    result = {
        "citation_id": citation.id,
        "citation_no": citation.citation_no,
        "title": citation.title_snapshot,
        "publisher": citation.publisher_snapshot,
        "version_no": citation.version_no_snapshot,
        "locator_text": knowledge.format_locator(locator, citation.title_snapshot),
        "scope": citation.scope_snapshot,
    }
    if db is not None and actor is not None:
        try:
            result["source_ref"] = build_source_ref(actor, db, "knowledge_version", citation.version_id)
        except AppError as exc:
            if exc.code != "NOT_FOUND":
                raise
            result["source_ref"] = unlinked_source_ref()
    return result


def message_view(db: Session, message: Message, actor: Actor | None = None) -> dict:
    citations = db.scalars(
        select(MessageCitation).where(MessageCitation.message_id == message.id).order_by(MessageCitation.citation_no)
    ).all()
    feedback = db.scalar(select(Feedback).where(Feedback.message_id == message.id))
    return {
        "id": message.id,
        "role": message.role,
        "content": message.content,
        "answer_status": message.answer_status,
        "reason_code": message.reason_code,
        "created_at": iso(message.created_at),
        "citations": [citation_view(c, db=db, actor=actor) for c in citations],
        "feedback": (
            {"rating": feedback.rating, "issue_type": feedback.issue_type, "status": feedback.status}
            if feedback
            else None
        ),
    }


def list_conversations(actor: Actor, db: Session, scope: str | None = None) -> list[dict]:
    stmt = select(Conversation).where(
        Conversation.user_id == actor.user_id, Conversation.deleted_at.is_(None)
    )
    if scope:
        stmt = stmt.where(Conversation.scope == scope)
    items = db.scalars(stmt.order_by(Conversation.last_message_at.desc())).all()
    return [conversation_view(i) for i in items]


def create_conversation(actor: Actor, db: Session, scope: str, title: str | None) -> dict:
    if scope not in SCOPES:
        raise invalid("未知的会话范围")
    conversation = Conversation(user_id=actor.user_id, scope=scope, title=(title or "新会话")[:160])
    db.add(conversation)
    db.commit()
    return conversation_view(conversation, 0)


def get_conversation(actor: Actor, db: Session, conversation_id: int) -> dict:
    conversation = _owned(actor, db, conversation_id)
    messages = db.scalars(
        select(Message).where(Message.conversation_id == conversation.id, Message.role != "rag_pending").order_by(Message.id)
    ).all()
    snapshot = None
    if messages:
        last = [m for m in messages if m.role == "assistant" and m.query_snapshot_json]
        if last:
            snapshot = json.loads(last[-1].query_snapshot_json or "{}")
    return {"conversation": conversation_view(conversation), "messages": [message_view(db, m, actor=actor) for m in messages], "snapshot": snapshot}


def rename_conversation(actor: Actor, db: Session, conversation_id: int, title: str) -> dict:
    conversation = _owned(actor, db, conversation_id)
    if not title.strip():
        raise invalid("标题不能为空")
    conversation.title = title.strip()[:160]
    db.commit()
    return conversation_view(conversation)


def delete_conversation(actor: Actor, db: Session, conversation_id: int) -> dict:
    conversation = _owned(actor, db, conversation_id)
    conversation.deleted_at = clock.now().replace(tzinfo=None)
    db.commit()
    return {"ok": True}


def send_message(
    actor: Actor, db: Session, conversation_id: int, content: str, client_request_id: str
) -> dict:
    conversation = _owned(actor, db, conversation_id)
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
            "status": "error", "answer": "", "citation_ids": [],
            "reason_code": exc.code if isinstance(exc, AppError) else "GENERATION_ERROR",
        }
        result["_latency"] = getattr(exc, "_rag_metrics", _new_metrics(actor))
        snapshot, evidence = {}, []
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
    conversation = _owned(actor, db, conversation_id)
    if not isinstance(request_id, str) or not 4 <= len(request_id) <= 64:
        raise invalid("request_id 长度必须为 4–64")
    scope = conversation.scope
    metrics = _new_metrics(actor, gate_reason="USER_CANCELLED")
    mode = db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id == actor.user_id))
    if scope == "campus" and mode is not None and mode.mode == "local_gateway":
        metrics.update(split=True, total_ms=None, provider="local_gateway", model_name=mode.model_name)
    assistant, inserted = _insert_assistant_if_absent(
        actor, db, conversation_id, request_id,
        result={"status": "cancelled", "reason_code": "USER_CANCELLED", "answer": "", "citation_ids": [], "_latency": metrics},
        snapshot={}, evidence=[], scope=scope, started=clock.now(),
    )
    return {"user": None, "assistant": message_view(db, assistant, actor=actor), "replayed": not inserted}


def _insert_assistant_if_absent(
    actor: Actor, db: Session, conversation_id: int, request_id: str,
    *, result: dict, snapshot: dict, evidence: list[dict], scope: str, started,
) -> tuple[Message, bool]:
    from app.db.models import DocumentChunk

    if db.get_bind().dialect.name not in ("sqlite", "postgresql"):
        raise RuntimeError(
            "B12-1 的问答写事务原语仅实现 SQLite；"
            "非 SQLite 后端需要另写并发原语（MySQL 8 未实现）"
        )
    selected = {f"S{number}" for number in (result.get("citation_ids") or [])}
    for attempt in range(5):
        try:
            db.rollback()
            db_locks.begin_write_tx(db)
            db_locks.lock_versions_for_share(db, [item["version_id"] for item in evidence])
            live_chunk_ids = set(db.scalars(select(DocumentChunk.id).where(
                DocumentChunk.id.in_([item["chunk_id"] for item in evidence])
            )).all())
            candidate = dict(result)
            numbers = list(result.get("citation_ids") or [])
            for number in numbers:
                item = evidence[number - 1]
                try:
                    usable = build_source_ref(actor, db, "knowledge_version", item["version_id"])["usable"]
                except AppError as exc:
                    if exc.code != "NOT_FOUND":
                        raise
                    usable = False
                if not usable or item["chunk_id"] not in live_chunk_ids:
                    candidate.update(status="refused", reason_code="SOURCE_UNAVAILABLE", answer="")
                    numbers = []
                    break
            now = clock.now().replace(tzinfo=None)
            user_llm = db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id == actor.user_id))
            effective_provider = user_llm.mode if user_llm is not None else settings.model_provider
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
                    "query_snapshot_json": json.dumps(snapshot, ensure_ascii=False, default=str),
                    "config_snapshot_json": json.dumps(
                        {"provider": effective_provider, "top_k": 5, "chunk_target": 600, "scope": scope}, ensure_ascii=False
                    ),
                    "latency_json": json.dumps(_completed_metrics(actor, candidate, started), ensure_ascii=False),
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
                    db.add(MessageCitation(
                        message_id=assistant.id, citation_no=number,
                        chunk_id=item["chunk_id"], version_id=item["version_id"],
                        quote_snapshot=item["text"],
                        locator_snapshot=json.dumps(item["locator"], ensure_ascii=False),
                        title_snapshot=item["title"], publisher_snapshot=item["publisher"],
                        version_no_snapshot=item["version_no"], scope_snapshot=item["scope"],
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
                    {"now": now.isoformat(sep=" "), "conversation_id": conversation_id},
                )
            db.commit()
            return assistant, inserted
        except IntegrityError:
            db.rollback()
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
            if not db_locks.is_lock_contention(exc) or attempt == 4:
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
        raise


def _answer_with_metrics(actor: Actor, db: Session, conversation: Conversation, text: str, metrics: dict):
    scope = conversation.scope
    def finish(result, snapshot, evidence):
        result["_latency"] = metrics
        if not metrics.get("gate_reason"):
            metrics["gate_reason"] = result.get("reason_code")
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
    snapshot = knowledge.resolve_access(actor, db, scope)
    if snapshot.get("school_kb_unavailable"):
        return finish({"status": "refused", "answer": "你所在学校暂未开通校园知识库，可在设置中绑定重庆文理学院体验",
                "citation_ids": [], "reason_code": "SCHOOL_KB_UNAVAILABLE"}, snapshot, [])
    usable = snapshot["usable_version_ids"]

    if not usable:
        if snapshot["requires_condition"]:
            message = (
                "要判断这条内容是否适用于你，需要先确认你的年级和院系。"
                "已发布资料按适用对象分别维护，请补充后再提问。"
            )
            return finish({"status": "clarify", "answer": message, "citation_ids": [], "reason_code": "MISSING_SCOPE_CONDITION"}, snapshot, [])
        if scope == "personal":
            message = "你的学习资料库里还没有可用文件。请先在「学习资料」上传，再针对文件提问。"
            reason = "NO_PERSONAL_DOCUMENT"
        else:
            message = "已发布的校园资料中没有覆盖这个问题的内容，我不会根据常识推测学校规定。"
            reason = "NO_PUBLISHED_SOURCE"
        return finish({"status": "refused", "answer": message, "citation_ids": [], "reason_code": reason}, snapshot, [])

    metrics["retrieval_executed"] = True
    evidence = retrieval.retrieve(db, text, usable)
    metrics.update(getattr(evidence, "metrics", {}))
    if not hasattr(evidence, "metrics"):
        metrics.update(raw_candidate_count=len(evidence), retrieval_count=len(evidence))
    if not evidence:
        return finish({
            "status": "refused",
            "answer": "当前可用资料中没有找到能支持回答的片段。",
            "citation_ids": [],
            "reason_code": "NO_EVIDENCE",
        }, snapshot, [])

    llm_override = None
    if user_llm is not None:
        if user_llm.mode == "mock":
            llm_override = MockLLMProvider()
        elif user_llm.mode == "byok":
            llm_override = OpenAICompatibleLLMProvider(
                base_url=user_llm.base_url,
                api_key=decrypt_secret(user_llm.api_key_ciphertext, user_llm.api_key_nonce, user_llm.key_version),
                model=user_llm.model_name, timeout=settings.llm_timeout_seconds)
    if llm_override is None:
        llm_override = get_llm()
    _provider_metrics(metrics, llm_override, user_llm.mode if user_llm else settings.model_provider)
    result = validate_citations(build_answer(text, evidence, scope, llm_override=llm_override), evidence)
    return finish(result, snapshot, evidence)


def _request_assistant(db, conversation_id, request_id):
    return db.scalar(select(Message).where(Message.conversation_id == conversation_id,
        Message.request_id == request_id, Message.role == "assistant"))


def _split_owned(actor, db, conversation_id):
    conversation = _owned(actor, db, conversation_id)
    if conversation.scope != "campus":
        raise AppError("SPLIT_PROTOCOL_SCOPE_FORBIDDEN", "该范围不允许分体协议", 403)
    mode = db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id == actor.user_id))
    if mode is None or mode.mode != "local_gateway":
        raise AppError("LOCAL_GATEWAY_NOT_ENABLED", "未启用本机网关", 409)
    return conversation


def _retrieval_inputs(actor, db, scope, content, metrics):
    for key, value in _new_metrics(actor).items():
        metrics.setdefault(key, value)
    def stopped(result, snapshot):
        metrics["gate_reason"] = result["reason_code"]
        result["_latency"] = metrics
        return result, snapshot, []
    snapshot = knowledge.resolve_access(actor, db, scope)
    if snapshot.get("school_kb_unavailable"):
        return stopped({"status": "refused", "answer": "你所在学校暂未开通校园知识库", "reason_code": "SCHOOL_KB_UNAVAILABLE", "citation_ids": []}, snapshot)
    if not snapshot["usable_version_ids"]:
        clarify = snapshot["requires_condition"]
        return stopped({"status": "clarify" if clarify else "refused", "answer": "请补充年级和院系" if clarify else "当前没有可用资料",
                "reason_code": "MISSING_SCOPE_CONDITION" if clarify else "NO_PUBLISHED_SOURCE", "citation_ids": []}, snapshot)
    metrics["retrieval_executed"] = True
    evidence = retrieval.retrieve(db, content, snapshot["usable_version_ids"], metrics=metrics)
    result = None if evidence else {"status": "refused", "answer": "当前可用资料中没有找到能支持回答的片段。", "reason_code": "NO_EVIDENCE", "citation_ids": []}
    if result is not None:
        result["_latency"] = metrics
    return result, snapshot, evidence


def prepare_retrieval(actor, db, conversation_id, content, client_request_id):
    conversation = _split_owned(actor, db, conversation_id)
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
        issued = None if result else tickets.issue(actor.user_id, conversation_id, client_request_id, content, evidence)
    except Exception as exc:
        metrics.update(getattr(exc, "_rag_metrics", {}))
        metrics["gate_reason"] = exc.code if isinstance(exc, AppError) else "GENERATION_ERROR"
        db.rollback()
        if db.scalar(select(Message.id).where(Message.conversation_id == conversation_id,
                Message.request_id == client_request_id, Message.role == "user")) is None:
            db.add(Message(conversation_id=conversation_id, request_id=client_request_id, role="user", content=content))
            db.commit()
        _insert_assistant_if_absent(actor, db, conversation_id, client_request_id,
            result={"status":"error", "answer":"", "citation_ids":[],
                    "reason_code":metrics["gate_reason"], "_latency":metrics},
            snapshot=snapshot, evidence=[], scope="campus", started=started)
        raise
    if result:
        # The terminal no-evidence path uses the established user/assistant behavior.
        user = Message(conversation_id=conversation_id, request_id=client_request_id, role="user", content=content)
        db.add(user); db.commit()
        assistant, inserted = _insert_assistant_if_absent(actor,db,conversation_id,client_request_id,
            result=result,snapshot=snapshot,evidence=[],scope="campus",started=clock.now())
        return {"status": assistant.answer_status, "replayed": not inserted,
                "assistant": message_view(db,assistant,actor=actor), "retrieval_ticket": None}
    token, payload = issued
    # A short-lived server-only staging row retains the question, never the external ticket.
    # Commit atomically turns it into the user message after claiming the ticket jti.
    db.execute(delete(Message).where(Message.conversation_id == conversation_id,
        Message.role == "rag_pending", Message.created_at < clock.now().replace(tzinfo=None)-timedelta(seconds=300)))
    db.add(Message(conversation_id=conversation_id, request_id=payload["jti"], role="rag_pending", content=content,
                   latency_json=json.dumps(metrics, ensure_ascii=False)))
    db.commit()
    system, user = build_prompts(content,evidence)
    return {"status": "ready", "replayed": False, "client_request_id": client_request_id,
            "retrieval_ticket": token, "expires_at": payload["exp"], "system_prompt": system,
            "user_prompt": user, "evidence": evidence}


def commit_local_answer(actor, db, conversation_id, retrieval_ticket, answer_text):
    _split_owned(actor,db,conversation_id)
    payload = tickets.verify(retrieval_ticket,actor.user_id,conversation_id)
    if not answer_text or len(answer_text) > 4000:
        raise invalid("回答长度必须为 1–4000")
    result = result_from_text(answer_text,payload["ev"])
    if result["status"] == "error":
        raise invalid("回答引用编号无效",result["reason_code"])
    for attempt in range(5):
        try:
            db.rollback()
            db_locks.begin_write_tx(db)
            _split_owned(actor,db,conversation_id)
            ticket_use = RetrievalTicketUse(jti=payload["jti"], user_id=actor.user_id, conversation_id=conversation_id,
                request_id=payload["req_id"], expires_at=datetime.fromtimestamp(payload["exp"],timezone.utc).replace(tzinfo=None),
                used_at=clock.now().replace(tzinfo=None))
            db.add(ticket_use)
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                if db.get(RetrievalTicketUse,payload["jti"]) is not None:
                    raise AppError("TICKET_REPLAYED", "票据已使用", 409) from None
                raise
            pending = db.scalar(select(Message).where(Message.conversation_id==conversation_id,
                Message.request_id==payload["jti"], Message.role=="rag_pending"))
            if pending is None or hashlib.sha256(pending.content.encode()).hexdigest()!=payload["q_sha256"]:
                raise AppError("TICKET_INVALID", "检索票据无效", 403)
            metrics = {**_new_metrics(actor), **json.loads(pending.latency_json or "{}"),
                       "split": True, "total_ms": None, "provider": "local_gateway"}
            mode = db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id == actor.user_id))
            metrics["model_name"] = mode.model_name if mode else None
            user = Message(conversation_id=conversation_id, request_id=payload["req_id"], role="user", content=pending.content)
            db.add(user);db.delete(pending)
            version_ids = [i["version_id"] for i in payload["ev"]]
            db_locks.lock_versions_for_share(db,version_ids)
            snapshot = knowledge.resolve_access(actor,db,"campus")
            allowed = set(snapshot["usable_version_ids"])
            evidence, unavailable = [], False
            for number, ev in enumerate(payload["ev"],1):
                chunk = db.get(DocumentChunk,ev["chunk_id"])
                version = db.get(DocumentVersion,ev["version_id"])
                if chunk is None or version is None or chunk.version_id!=ev["version_id"] or version.id not in allowed:
                    unavailable=True
                    continue
                title,publisher,is_demo,scope = retrieval._version_meta(db,version)
                evidence.append({**ev,"text":chunk.content,"locator":json.loads(chunk.locator_json or "{}"),
                    "title":title,"publisher":publisher,"version_no":version.version_no,"scope":scope,
                    "source_id":f"S{number}","build_id":version.id})
            candidate=dict(result)
            if unavailable:
                candidate.update(status="refused",reason_code="SOURCE_UNAVAILABLE",answer="",citation_ids=[])
                metrics["gate_reason"] = "SOURCE_UNAVAILABLE"
            if _request_assistant(db,conversation_id,payload["req_id"]) is not None:
                raise AppError("TICKET_REPLAYED", "票据已使用",409)
            assistant=Message(conversation_id=conversation_id,request_id=payload["req_id"],role="assistant",
                content=candidate["answer"],answer_status=candidate["status"],reason_code=candidate["reason_code"],
                query_snapshot_json=json.dumps(snapshot,ensure_ascii=False,default=str),
                config_snapshot_json=json.dumps({"provider":"local_gateway","top_k":5,"chunk_target":600,"scope":"campus"}),
                latency_json=json.dumps(metrics, ensure_ascii=False))
            db.add(assistant);db.flush()
            selected=set(candidate["citation_ids"])
            for number,item in enumerate(evidence,1):
                if number in selected:
                    db.add(MessageCitation(message_id=assistant.id,citation_no=number,chunk_id=item["chunk_id"],
                        version_id=item["version_id"],quote_snapshot=item["text"],locator_snapshot=json.dumps(item["locator"],ensure_ascii=False),
                        title_snapshot=item["title"],publisher_snapshot=item["publisher"],version_no_snapshot=item["version_no"],scope_snapshot=item["scope"]))
                db.add(RetrievalRecord(message_id=assistant.id,chunk_id=item["chunk_id"],build_id=item["version_id"],
                    rank=item["rank"],raw_distance=item["raw_distance"],selected=number in selected))
            conversation=_owned(actor,db,conversation_id)
            conversation.last_message_at=clock.now().replace(tzinfo=None)
            if conversation.title in {"新会话",""}:conversation.title=user.content[:30]
            db.commit()
            return {"user":message_view(db,user,actor=actor),"assistant":message_view(db,assistant,actor=actor),"replayed":False}
        except OperationalError as exc:
            db.rollback()
            if not db_locks.is_lock_contention(exc) or attempt==4:raise
            time.sleep(.05*(attempt+1))
        except IntegrityError:
            db.rollback()
            if _request_assistant(db,conversation_id,payload["req_id"]) is not None:
                raise AppError("TICKET_REPLAYED", "票据已使用",409) from None
            raise
        except Exception:
            db.rollback()
            raise


def _sse(name, payload):
    return f"event: {name}\ndata: {json.dumps(payload,ensure_ascii=False,default=str)}\n\n"


def stream_message(actor, db, conversation_id, content, client_request_id):
    conversation=_owned(actor,db,conversation_id)
    scope=conversation.scope
    def events():
        started=clock.now();tick=time.perf_counter();metrics=_new_metrics(actor,stream=True,retrieval_ms=None,rerank_ms=None,ttft_ms=None)
        existing=_request_assistant(db,conversation_id,client_request_id)
        if existing:
            yield _sse("done",{"replayed":True,"assistant":message_view(db,existing,actor=actor),"ttft_ms":0})
            return
        evidence,snapshot=[],{}
        persisted = None
        result={"status":"error","answer":"","citation_ids":[],"reason_code":"GENERATION_ERROR"}
        try:
            db.add(Message(conversation_id=conversation_id,request_id=client_request_id,role="user",content=content.strip()))
            db.commit()
            yield _sse("stage",{"stage":"retrieving"})
            mode=db.scalar(select(UserLlmSetting).where(UserLlmSetting.user_id==actor.user_id))
            if scope=="study" or (mode and mode.mode=="local_gateway"):
                result,snapshot,evidence=_answer(actor,db,conversation,content)
                metrics.update(result.get("_latency", {}))
            else:
                result,snapshot,evidence=_retrieval_inputs(actor,db,scope,content,metrics)
            yield _sse("stage",{"stage":"reranking"})
            yield _sse("sources",{"sources":[{"citation_no":n,"title":i["title"],"publisher":i["publisher"],
                "version_no":i["version_no"],"locator_text":knowledge.format_locator(i["locator"],i["title"]),
                "scope":i["scope"],"section_id":i.get("section_id")} for n,i in enumerate(evidence,1)]})
            if result is None:
                yield _sse("stage",{"stage":"generating"})
                if mode and mode.mode=="byok":
                    llm=OpenAICompatibleLLMProvider(mode.base_url,decrypt_secret(mode.api_key_ciphertext,mode.api_key_nonce,mode.key_version),mode.model_name,settings.llm_timeout_seconds)
                else:
                    llm=MockLLMProvider() if mode and mode.mode=="mock" else get_llm()
                _provider_metrics(metrics, llm, mode.mode if mode else settings.model_provider)
                system,user=build_prompts(content,evidence)
                if isinstance(llm,MockLLMProvider):
                    answer=build_answer(content,evidence,scope,llm_override=llm)["answer"]
                    stream=llm.generate_stream(system,answer)
                else:
                    stream=llm.generate_stream(system,user)
                pieces=[]
                for piece in stream:
                    if not pieces:metrics["ttft_ms"]=int((time.perf_counter()-tick)*1000)
                    pieces.append(piece)
                    yield _sse("delta",{"text":piece})
                result=result_from_text("".join(pieces),evidence)
                if _generation_hook is not None:_generation_hook()
        except GeneratorExit:
            result={"status":"cancelled","answer":"","citation_ids":[],"reason_code":"USER_CANCELLED",
                    "_latency":{**metrics,"gate_reason":"USER_CANCELLED"}}
            _insert_assistant_if_absent(actor,db,conversation_id,client_request_id,
                result=result,snapshot=snapshot,evidence=[],scope=scope,started=started)
            return
        except Exception as exc:
            metrics.update(getattr(exc, "_rag_metrics", {}))
            result={"status":"error","answer":"","citation_ids":[],"reason_code":exc.code if isinstance(exc,AppError) else "GENERATION_ERROR"}
            result["_latency"] = metrics
            # Persist before exposing the terminal error; a client may close the
            # generator as soon as it receives this event.
            persisted = _insert_assistant_if_absent(actor,db,conversation_id,client_request_id,
                result=result,snapshot=snapshot,evidence=evidence,scope=scope,started=started)
            yield _sse("error",{"code":result["reason_code"],"message":"回答生成暂时不可用"})
        result["_latency"]=metrics
        try:
            assistant,inserted=persisted if persisted is not None else _insert_assistant_if_absent(
                actor,db,conversation_id,client_request_id,
                result=result,snapshot=snapshot,evidence=evidence,scope=scope,started=started)
            view=message_view(db,assistant,actor=actor)
            if assistant.reason_code=="SOURCE_UNAVAILABLE":
                yield _sse("revoked",{"reason_code":"SOURCE_UNAVAILABLE","message":"引用资料在生成期间已被撤回或删除，该回答已拦截。"})
        except Exception:
            db.rollback();inserted=True
            view={"id":None,"role":"assistant","content":"","answer_status":"error","reason_code":"GENERATION_ERROR","created_at":iso(clock.now()),"citations":[],"feedback":None}
            yield _sse("error",{"code":"GENERATION_ERROR","message":"回答保存暂时不可用"})
        yield _sse("done",{"replayed":not inserted,"assistant":view,"ttft_ms":metrics["ttft_ms"]})
    return events()


def submit_feedback(
    actor: Actor, db: Session, message_id: int, rating: str, issue_type: str, comment: str
) -> dict:
    message = db.get(Message, message_id)
    if message is None:
        raise not_found("消息不存在")
    conversation = db.get(Conversation, message.conversation_id)
    if conversation is None or conversation.user_id != actor.user_id:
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


def _owned(actor: Actor, db: Session, conversation_id: int) -> Conversation:
    conversation = db.get(Conversation, conversation_id)
    if conversation is None or conversation.user_id != actor.user_id or conversation.deleted_at is not None:
        raise not_found("会话不存在或已不可访问")
    return conversation
