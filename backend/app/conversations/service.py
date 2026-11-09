"""会话与问答：四类结果、引用快照、反馈。"""
from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.service import Actor
from app.core.clock import clock, iso
from app.core.errors import conflict, invalid, not_found
from app.db.models import (
    Conversation,
    Feedback,
    Message,
    MessageCitation,
    RetrievalRecord,
)
from app.knowledge import service as knowledge
from app.rag import retrieval
from app.rag.answering import build_answer, validate_citations

SCOPES = {"campus", "personal", "study"}
MAX_CONTENT = 2000


def conversation_view(item: Conversation, message_count: int | None = None) -> dict:
    return {
        "id": item.id,
        "scope": item.scope,
        "title": item.title,
        "created_at": iso(item.created_at),
        "last_message_at": iso(item.last_message_at),
        "message_count": message_count,
    }


def citation_view(citation: MessageCitation) -> dict:
    locator = json.loads(citation.locator_snapshot or "{}")
    return {
        "citation_id": citation.id,
        "citation_no": citation.citation_no,
        "title": citation.title_snapshot,
        "publisher": citation.publisher_snapshot,
        "version_no": citation.version_no_snapshot,
        "locator_text": knowledge.format_locator(locator, citation.title_snapshot),
        "scope": citation.scope_snapshot,
    }


def message_view(db: Session, message: Message) -> dict:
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
        "citations": [citation_view(c) for c in citations],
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
        select(Message).where(Message.conversation_id == conversation.id).order_by(Message.id)
    ).all()
    snapshot = None
    if messages:
        last = [m for m in messages if m.role == "assistant" and m.query_snapshot_json]
        if last:
            snapshot = json.loads(last[-1].query_snapshot_json or "{}")
    return {"conversation": conversation_view(conversation), "messages": [message_view(db, m) for m in messages], "snapshot": snapshot}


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
        return {"user": None, "assistant": message_view(db, existing), "replayed": True}

    user_message = Message(
        conversation_id=conversation.id,
        request_id=client_request_id,
        role="user",
        content=text,
    )
    db.add(user_message)
    if conversation.title in {"新会话", ""}:
        conversation.title = text[:30]
    conversation.last_message_at = clock.now().replace(tzinfo=None)
    db.flush()

    started = clock.now()
    result, snapshot, evidence = _answer(actor, db, conversation, text)

    assistant = Message(
        conversation_id=conversation.id,
        request_id=client_request_id,
        role="assistant",
        content=result["answer"],
        answer_status=result["status"],
        reason_code=result.get("reason_code", ""),
        query_snapshot_json=json.dumps(snapshot, ensure_ascii=False, default=str),
        config_snapshot_json=json.dumps(
            {"provider": "mock", "top_k": 5, "chunk_target": 600, "scope": conversation.scope}, ensure_ascii=False
        ),
        latency_json=json.dumps(
            {"total_ms": int((clock.now() - started).total_seconds() * 1000)}, ensure_ascii=False
        ),
    )
    db.add(assistant)
    db.flush()

    for number in result.get("citation_ids") or []:
        item = evidence[number - 1]
        db.add(
            MessageCitation(
                message_id=assistant.id,
                citation_no=number,
                chunk_id=item["chunk_id"],
                version_id=item["version_id"],
                quote_snapshot=item["text"],
                locator_snapshot=json.dumps(item["locator"], ensure_ascii=False),
                title_snapshot=item["title"],
                publisher_snapshot=item["publisher"],
                version_no_snapshot=item["version_no"],
                scope_snapshot=item["scope"],
            )
        )
    for item in evidence:
        db.add(
            RetrievalRecord(
                message_id=assistant.id,
                chunk_id=item["chunk_id"],
                build_id=item["build_id"],
                rank=item["rank"],
                raw_distance=item["raw_distance"],
                selected=item["source_id"] in {f"S{n}" for n in (result.get("citation_ids") or [])},
            )
        )

    conversation.last_message_at = clock.now().replace(tzinfo=None)
    db.commit()
    return {
        "user": message_view(db, user_message),
        "assistant": message_view(db, assistant),
        "replayed": False,
    }


def _answer(actor: Actor, db: Session, conversation: Conversation, text: str):
    scope = conversation.scope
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
        return {"status": "answered", "answer": answer, "citation_ids": [], "reason_code": "STUDY_SUMMARY"}, snapshot, []

    snapshot = knowledge.resolve_access(actor, db, scope)
    usable = snapshot["usable_version_ids"]

    if not usable:
        if snapshot["requires_condition"]:
            message = (
                "要判断这条内容是否适用于你，需要先确认你的年级和院系。"
                "已发布资料按适用对象分别维护，请补充后再提问。"
            )
            return {"status": "clarify", "answer": message, "citation_ids": [], "reason_code": "MISSING_SCOPE_CONDITION"}, snapshot, []
        if scope == "personal":
            message = "你的学习资料库里还没有可用文件。请先在「学习资料」上传，再针对文件提问。"
            reason = "NO_PERSONAL_DOCUMENT"
        else:
            message = "已发布的校园资料中没有覆盖这个问题的内容，我不会根据常识推测学校规定。"
            reason = "NO_PUBLISHED_SOURCE"
        return {"status": "refused", "answer": message, "citation_ids": [], "reason_code": reason}, snapshot, []

    evidence = retrieval.retrieve(db, text, usable)
    if not evidence:
        return {
            "status": "refused",
            "answer": "当前可用资料中没有找到能支持回答的片段。",
            "citation_ids": [],
            "reason_code": "NO_EVIDENCE",
        }, snapshot, []

    result = validate_citations(build_answer(text, evidence, scope), evidence)
    return result, snapshot, evidence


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
