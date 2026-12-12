"""持久化模型。

集中声明 schema 以保证外键与唯一约束一致；业务规则在 services 中实现。
所有时间列保存 UTC（naive datetime 视为 UTC），学习日期另存 local_date。
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Time,
    UniqueConstraint,
    false,
    true,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "user"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(16), default="student", nullable=False)  # student / admin
    display_name: Mapped[str] = mapped_column(String(64), default="同学", nullable=False)
    department: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    grade: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)

    school_id: Mapped[int | None] = mapped_column(ForeignKey("school.id", ondelete="SET NULL"), nullable=True, index=True)
    major: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    graduation_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    school_verified_type: Mapped[str] = mapped_column(String(24), nullable=False, server_default="self_selected")
    school_changed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    target_track: Mapped[str] = mapped_column(String(24), nullable=False, server_default="")


class UserSession(Base):
    __tablename__ = "user_session"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    csrf_token: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    user_agent: Mapped[str] = mapped_column(String(255), default="")
    ip_hint: Mapped[str] = mapped_column(String(64), default="")


class MutationRecord(Base):
    """客户端幂等键：作用域 (user_id, action, key) 内同键同内容返回原结果，异内容 409。

    B03-01：主键由全局 ``key`` 改为复合 ``(user_id, action, key)``，异用户/异动作
    相同 key 互相独立；新增 ``status``（active/invalidated，B06 消费失效语义）、
    ``expires_at``（可空）与 ``resource_refs_json``（非空默认 []）。全部旧字段与
    原 created_at 保留。原子 claim/全入口 CAS 在 B03-02/03 实现，本步仅存储与
    旧 replay/remember 的最小兼容查询。
    """

    __tablename__ = "mutation_record"

    # 声明顺序即复合主键顺序：(user_id, action, key)。
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    action: Mapped[str] = mapped_column(String(48), primary_key=True, default="")
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64), default="")
    result_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", server_default="active")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    resource_refs_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]", server_default="[]")


class StudyPlan(Base):
    __tablename__ = "study_plan"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    goal: Mapped[str] = mapped_column(Text, default="")
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    daily_minutes: Mapped[int] = mapped_column(Integer, default=60)
    status: Mapped[str] = mapped_column(String(16), default="active")  # active / archived
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    client_uuid: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sync_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0", index=True)


class StudyTask(Base):
    __tablename__ = "study_task"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("study_plan.id", ondelete="SET NULL"), index=True)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    scheduled_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    planned_start_time: Mapped[time | None] = mapped_column(Time)
    estimated_minutes: Mapped[int] = mapped_column(Integer, default=25)
    priority: Mapped[str] = mapped_column(String(8), default="normal")  # low / normal / high
    status: Mapped[str] = mapped_column(String(16), default="todo")  # todo / done / archived
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    client_uuid: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sync_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0", index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="task")
    due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class TaskEvent(Base):
    """任务完成事件与操作审计：重复完成不新增事件。"""

    __tablename__ = "task_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("study_task.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)  # completed / reopened / rescheduled
    local_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class FocusSession(Base):
    __tablename__ = "focus_session"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("study_task.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(16), default="running")  # running/paused/completed/cancelled
    target_minutes: Mapped[int] = mapped_column(Integer, default=25)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_resumed_at: Mapped[datetime | None] = mapped_column(DateTime)
    accumulated_seconds: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=1)
    client_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    client_uuid: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sync_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0", index=True)


class FocusInterval(Base):
    __tablename__ = "focus_interval"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("focus_session.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    start_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class DailyCheckin(Base):
    __tablename__ = "daily_checkin"
    __table_args__ = (UniqueConstraint("user_id", "local_date", name="uq_checkin_user_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    local_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    note: Mapped[str] = mapped_column(Text, default="")
    share_note: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    client_uuid: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sync_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0", index=True)


class Document(Base):
    __tablename__ = "document"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(64), default="综合")
    scope: Mapped[str] = mapped_column(String(16), default="campus", index=True)  # campus / personal
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    school_id: Mapped[int | None] = mapped_column(ForeignKey("school.id", ondelete="SET NULL"), nullable=True, index=True)


class DocumentVersion(Base):
    __tablename__ = "document_version"
    __table_args__ = (UniqueConstraint("document_id", "version_no", name="uq_version_no"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"), index=True)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    file_name: Mapped[str] = mapped_column(String(255), default="")
    file_path: Mapped[str] = mapped_column(String(500), default="")
    file_hash: Mapped[str] = mapped_column(String(64), default="")
    file_type: Mapped[str] = mapped_column(String(16), default="txt")
    publisher: Mapped[str] = mapped_column(String(120), default="重庆文理学院")
    source_url: Mapped[str] = mapped_column(String(500), default="")
    published_at: Mapped[date | None] = mapped_column(Date)
    effective_at: Mapped[date | None] = mapped_column(Date)
    expires_at: Mapped[date | None] = mapped_column(Date)
    departments_json: Mapped[str] = mapped_column(Text, default="[]")
    grades_json: Mapped[str] = mapped_column(Text, default="[]")
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    embedding_dimension: Mapped[int] = mapped_column(Integer, default=0)
    build_state: Mapped[str] = mapped_column(String(16), default="pending")
    needs_ocr: Mapped[bool] = mapped_column(Boolean, default=False)
    error_message: Mapped[str] = mapped_column(String(500), default="")
    withdraw_reason: Mapped[str] = mapped_column(String(300), default="")
    uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    parser_version: Mapped[str] = mapped_column(String(32), nullable=False, server_default="v1")
    embedding_model: Mapped[str] = mapped_column(String(80), nullable=False, server_default="mock-hash-bigram-v1")


class DocumentChunk(Base):
    __tablename__ = "document_chunk"
    __table_args__ = (UniqueConstraint("version_id", "chunk_index", name="uq_chunk_index"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("document_version.id", ondelete="CASCADE"), index=True)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    heading_path: Mapped[str] = mapped_column(String(400), default="")
    locator_json: Mapped[str] = mapped_column(Text, default="{}")
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    embedding_json: Mapped[str] = mapped_column(Text, default="[]")
    section_id: Mapped[int | None] = mapped_column(ForeignKey("document_section.id", ondelete="SET NULL"), nullable=True, index=True)
    span_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    span_end: Mapped[int | None] = mapped_column(Integer, nullable=True)


class IngestionTask(Base):
    __tablename__ = "ingestion_task"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("document_version.id", ondelete="CASCADE"), index=True)
    stage: Mapped[str] = mapped_column(String(24), default="queued")
    status: Mapped[str] = mapped_column(String(16), default="queued")
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    progress: Mapped[float | None] = mapped_column(Float)
    error_message: Mapped[str] = mapped_column(String(500), default="")
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Conversation(Base):
    __tablename__ = "conversation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    scope: Mapped[str] = mapped_column(String(16), default="campus", index=True)  # campus/personal/study
    title: Mapped[str] = mapped_column(String(160), default="新会话")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_message_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)


class Message(Base):
    __tablename__ = "message"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversation.id", ondelete="CASCADE"), index=True)
    request_id: Mapped[str] = mapped_column(String(64), default="")
    role: Mapped[str] = mapped_column(String(16), default="user")  # user / assistant
    content: Mapped[str] = mapped_column(Text, default="")
    answer_status: Mapped[str | None] = mapped_column(String(16))  # answered/clarify/refused/error
    reason_code: Mapped[str] = mapped_column(String(48), default="")
    query_snapshot_json: Mapped[str] = mapped_column(Text, default="{}")
    config_snapshot_json: Mapped[str] = mapped_column(Text, default="{}")
    latency_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


Index("uq_message_assistant_request", Message.conversation_id, Message.request_id,
      unique=True, sqlite_where=text("role = 'assistant'"),
      postgresql_where=text("role = 'assistant'"))


class MessageCitation(Base):
    __tablename__ = "message_citation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("message.id", ondelete="CASCADE"), index=True)
    citation_no: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_id: Mapped[int] = mapped_column(ForeignKey("document_chunk.id", ondelete="CASCADE"))
    version_id: Mapped[int] = mapped_column(ForeignKey("document_version.id", ondelete="CASCADE"))
    quote_snapshot: Mapped[str] = mapped_column(Text, default="")
    locator_snapshot: Mapped[str] = mapped_column(Text, default="{}")
    title_snapshot: Mapped[str] = mapped_column(String(200), default="")
    publisher_snapshot: Mapped[str] = mapped_column(String(120), default="")
    version_no_snapshot: Mapped[int] = mapped_column(Integer, default=1)
    scope_snapshot: Mapped[str] = mapped_column(String(16), default="campus")


class RetrievalRecord(Base):
    __tablename__ = "retrieval_record"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("message.id", ondelete="CASCADE"), index=True)
    chunk_id: Mapped[int] = mapped_column(ForeignKey("document_chunk.id", ondelete="CASCADE"))
    build_id: Mapped[int | None] = mapped_column(Integer)
    rank: Mapped[int] = mapped_column(Integer, default=0)
    raw_distance: Mapped[float] = mapped_column(Float, default=0.0)
    selected: Mapped[bool] = mapped_column(Boolean, default=False)


class Feedback(Base):
    __tablename__ = "feedback"
    __table_args__ = (UniqueConstraint("message_id", "user_id", name="uq_feedback_message_user"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("message.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    rating: Mapped[str] = mapped_column(String(8), default="up")
    issue_type: Mapped[str] = mapped_column(String(24), default="")
    comment: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending/processing/resolved
    handler_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))
    resolution: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AgentRun(Base):
    __tablename__ = "agent_run"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    conversation_id: Mapped[int | None] = mapped_column(ForeignKey("conversation.id", ondelete="SET NULL"))
    message: Mapped[str] = mapped_column(Text, default="")
    intent: Mapped[str] = mapped_column(String(24), default="chat")
    status: Mapped[str] = mapped_column(String(16), default="completed")
    reply: Mapped[str] = mapped_column(Text, default="")
    tools_json: Mapped[str] = mapped_column(Text, default="[]")
    rounds: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class AgentAction(Base):
    __tablename__ = "agent_action"
    __table_args__ = (UniqueConstraint("mutation_key", name="uq_agent_mutation"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_run.id", ondelete="SET NULL"))
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    action_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    summary: Mapped[str] = mapped_column(String(300), default="")
    preview_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expected_version: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    result_json: Mapped[str] = mapped_column(Text, default="{}")
    mutation_key: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)


class ChatRoom(Base):
    __tablename__ = "chat_room"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), default="学习交流室")
    description: Mapped[str] = mapped_column(String(200), default="")
    is_open: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seq: Mapped[int] = mapped_column(Integer, default=0)

    school_id: Mapped[int | None] = mapped_column(ForeignKey("school.id", ondelete="SET NULL"), nullable=True, index=True)
    room_kind: Mapped[str] = mapped_column(String(24), nullable=False, server_default="campus")


class ChatMessage(Base):
    __tablename__ = "chat_message"
    __table_args__ = (
        UniqueConstraint("sender_id", "room_id", "client_message_id", name="uq_chat_client_msg"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    room_id: Mapped[int] = mapped_column(ForeignKey("chat_room.id", ondelete="CASCADE"), index=True)
    sender_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    client_message_id: Mapped[str] = mapped_column(String(64), nullable=False)
    content: Mapped[str] = mapped_column(String(2000), nullable=False)
    reply_to_id: Mapped[int | None] = mapped_column(ForeignKey("chat_message.id", ondelete="SET NULL"))
    room_seq: Mapped[int] = mapped_column(Integer, default=0)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    hidden_reason: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class RoomEvent(Base):
    __tablename__ = "room_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    room_id: Mapped[int] = mapped_column(ForeignKey("chat_room.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    message_id: Mapped[int | None] = mapped_column(ForeignKey("chat_message.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ChatReport(Base):
    __tablename__ = "chat_report"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("chat_message.id", ondelete="CASCADE"), index=True)
    reporter_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    reason: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(16), default="pending")
    handler_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))
    resolution: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ChatRestriction(Base):
    __tablename__ = "chat_restriction"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True)
    reason: Mapped[str] = mapped_column(String(300), default="")
    until: Mapped[datetime | None] = mapped_column(DateTime)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(Integer, index=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(32), default="")
    target_id: Mapped[int | None] = mapped_column(Integer)
    detail_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


Index("ix_task_owner_date", StudyTask.owner_id, StudyTask.scheduled_date)
Index("ix_focus_owner_status", FocusSession.owner_id, FocusSession.status)


# ---------------------------------------------------------------------------
# B08-B1 学业导入底座（五表；旧 26 模型保持不变）
# ---------------------------------------------------------------------------
class AcademicImportBatch(Base):
    """一次导入预览/提交的来源快照与版本锚点。"""

    __tablename__ = "academic_import_batch"
    __table_args__ = (
        Index("ix_academic_import_batch_user_status", "user_id", "status"),
        Index(
            "uq_academic_import_batch_committed_scope",
            "user_id",
            "kind",
            "term",
            "scope",
            unique=True,
            sqlite_where=text("status = 'committed'"),
            postgresql_where=text("status = 'committed'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # schedule / grades
    source_profile: Mapped[str] = mapped_column(String(32), nullable=False)  # p1_template
    source_format: Mapped[str] = mapped_column(String(8), nullable=False)  # xlsx/csv/tsv/pdf/json
    term: Mapped[str] = mapped_column(String(32), nullable=False)
    scope: Mapped[str] = mapped_column(String(8), nullable=False)  # partial / full
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # previewed/committed/expired/superseded
    preview_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    adapter_version: Mapped[str] = mapped_column(String(16), nullable=False)
    base_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    result_revision: Mapped[int | None] = mapped_column(Integer)
    identity_status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    source_file_sha256: Mapped[str | None] = mapped_column(String(64))
    source_file_name: Mapped[str | None] = mapped_column(String(255))


class AcademicImportRecord(Base):
    """预览批次内一条规范化 DTO 记录（不存原件字节）。"""

    __tablename__ = "academic_import_record"
    __table_args__ = (
        UniqueConstraint("batch_id", "record_key", name="uq_academic_import_record_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("academic_import_batch.id", ondelete="CASCADE"), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    row_ref: Mapped[str] = mapped_column(Text, nullable=False)
    record_key: Mapped[str] = mapped_column(Text, nullable=False)


class CourseMeeting(Base):
    """课表事实行：section_end/teacher/location 为可更新属性，不参与身份。"""

    __tablename__ = "course_meeting"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "term",
            "course_name",
            "weekday",
            "section_start",
            "weeks_csv",
            name="uq_course_meeting_identity",
        ),
        CheckConstraint("weekday BETWEEN 1 AND 7", name="ck_course_meeting_weekday"),
        CheckConstraint("section_start BETWEEN 1 AND 16", name="ck_course_meeting_section_start"),
        CheckConstraint("section_end BETWEEN 1 AND 16", name="ck_course_meeting_section_end"),
        CheckConstraint("section_start <= section_end", name="ck_course_meeting_section_order"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    term: Mapped[str] = mapped_column(String(32), nullable=False)
    course_name: Mapped[str] = mapped_column(String(200), nullable=False)
    teacher: Mapped[str | None] = mapped_column(String(100))
    location: Mapped[str | None] = mapped_column(String(200))
    campus: Mapped[str | None] = mapped_column(String(64), nullable=True)
    weekday: Mapped[int] = mapped_column(Integer, nullable=False)
    section_start: Mapped[int] = mapped_column(Integer, nullable=False)
    section_end: Mapped[int] = mapped_column(Integer, nullable=False)
    weeks_csv: Mapped[str] = mapped_column(Text, nullable=False)
    source_batch_id: Mapped[int | None] = mapped_column(
        ForeignKey("academic_import_batch.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class GradeAttempt(Base):
    """成绩事实行：唯一元组含课程名，attempt_key 不得跨课更新。"""

    __tablename__ = "grade_attempt"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "term", "course_name", "attempt_key", name="uq_grade_attempt_identity"
        ),
        CheckConstraint("credit IS NULL OR (credit >= 0 AND credit <= 30)", name="ck_grade_attempt_credit"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    term: Mapped[str] = mapped_column(String(32), nullable=False)
    course_name: Mapped[str] = mapped_column(String(200), nullable=False)
    course_kind: Mapped[str | None] = mapped_column(String(32))
    credit: Mapped[float | None] = mapped_column(Numeric(4, 2))
    score_raw: Mapped[str] = mapped_column(Text, nullable=False)
    score_numeric: Mapped[float | None] = mapped_column(Numeric(6, 2))
    gpa: Mapped[float | None] = mapped_column(Numeric(4, 2))
    attempt_key: Mapped[str] = mapped_column(String(64), nullable=False)
    source_batch_id: Mapped[int | None] = mapped_column(
        ForeignKey("academic_import_batch.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class AcademicImportAudit(Base):
    """导入审计元数据：只记动作/原因/数量，不存正文或原件。"""

    __tablename__ = "academic_import_audit"
    __table_args__ = (Index("ix_academic_import_audit_user_created", "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("academic_import_batch.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(16), nullable=False)  # preview / commit / reject
    reason_code: Mapped[str | None] = mapped_column(String(48))
    record_count: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)


class AcademicTermCalendar(Base):
    """全校公共教学日历；开学日期的周一规则由业务层校验。"""

    __tablename__ = "academic_term_calendar"
    __table_args__ = (
        UniqueConstraint("term", name="uq_academic_term_calendar_term"),
        CheckConstraint("total_weeks BETWEEN 1 AND 30", name="ck_academic_term_calendar_total_weeks"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    term: Mapped[str] = mapped_column(String(32), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    total_weeks: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    school_id: Mapped[int | None] = mapped_column(ForeignKey("school.id", ondelete="SET NULL"), nullable=True, index=True)


class AcademicCalendarEvent(Base):
    """学期内放假或停课日期；仅提供单向屏蔽信息。"""

    __tablename__ = "academic_calendar_event"
    __table_args__ = (
        UniqueConstraint("term", "event_date", name="uq_academic_calendar_event_term_date"),
        CheckConstraint("kind IN ('holiday', 'suspension')", name="ck_academic_calendar_event_kind"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    term: Mapped[str] = mapped_column(String(32), nullable=False)
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class AcademicBellSchedule(Base):
    """按校区配置的公共节次作息。"""

    __tablename__ = "academic_bell_schedule"
    __table_args__ = (
        UniqueConstraint("campus", "section_no", name="uq_academic_bell_schedule_campus_section"),
        CheckConstraint("section_no BETWEEN 1 AND 16", name="ck_academic_bell_schedule_section_no"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campus: Mapped[str] = mapped_column(String(64), nullable=False)
    section_no: Mapped[int] = mapped_column(Integer, nullable=False)
    start_time: Mapped[str] = mapped_column(String(5), nullable=False)
    end_time: Mapped[str] = mapped_column(String(5), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    school_id: Mapped[int | None] = mapped_column(ForeignKey("school.id", ondelete="SET NULL"), nullable=True, index=True)


class AcademicGraduationRule(Base):
    __tablename__ = "academic_graduation_rule"
    __table_args__ = (
        UniqueConstraint("department", "grade", "kind", "version_no", name="uq_academic_graduation_rule_version"),
        CheckConstraint("kind IN ('graduation','degree')", name="ck_academic_graduation_rule_kind"),
        CheckConstraint("version_no >= 1", name="ck_academic_graduation_rule_version"),
        CheckConstraint("status IN ('published','superseded','withdrawn')", name="ck_academic_graduation_rule_status"),
        Index(
            "uq_academic_graduation_rule_published", "department", "grade", "kind",
            unique=True, sqlite_where=text("status = 'published'"),
            postgresql_where=text("status = 'published'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    department: Mapped[str] = mapped_column(String(64), nullable=False)
    grade: Mapped[str] = mapped_column(String(16), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    source_version_id: Mapped[int] = mapped_column(ForeignKey("document_version.id", ondelete="RESTRICT"), nullable=False)
    rule_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    school_id: Mapped[int | None] = mapped_column(ForeignKey("school.id", ondelete="SET NULL"), nullable=True, index=True)


class TrackTarget(Base):
    __tablename__ = "track_target"
    __table_args__ = (
        UniqueConstraint("user_id", "track_kind", name="uq_track_target_user_kind"),
        CheckConstraint("track_kind IN ('kaoyan','competition','cert')", name="ck_track_target_kind"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), index=True, nullable=False)
    track_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    target_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class TrackSchoolRule(Base):
    __tablename__ = "track_school_rule"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    school_name: Mapped[str] = mapped_column(String(120), nullable=False)
    major_name: Mapped[str] = mapped_column(String(120), nullable=False)
    exam_subject: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    retest_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    admission_ratio: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_version_id: Mapped[int] = mapped_column(ForeignKey("document_version.id", ondelete="RESTRICT"), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class School(Base):
    __tablename__ = "school"
    id: Mapped[int] = mapped_column(Integer(), primary_key=True, autoincrement=False)
    code: Mapped[str] = mapped_column(String(16), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    province: Mapped[str] = mapped_column(String(32), nullable=False, server_default='')
    city: Mapped[str] = mapped_column(String(32), nullable=False, server_default='')
    email_domain: Mapped[str] = mapped_column(String(64), nullable=False, server_default='')
    has_campus_kb: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=false())
    is_active: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=true())
    default_period_times_json: Mapped[str] = mapped_column(Text(), nullable=False, server_default='[]')
    created_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, server_default=text('CURRENT_TIMESTAMP'))


class UserPreference(Base):
    __tablename__ = "user_preference"
    id: Mapped[int] = mapped_column(Integer(), Identity(always=False), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer(), ForeignKey('user.id', ondelete='CASCADE'), unique=True, nullable=False)
    current_term: Mapped[str] = mapped_column(String(32), nullable=False, server_default='')
    term_start_monday: Mapped[date | None] = mapped_column(Date(), nullable=True)
    gpa_scale: Mapped[str] = mapped_column(String(8), nullable=False, server_default='4.0')
    custom_period_times_json: Mapped[str] = mapped_column(Text(), nullable=False, server_default='[]')
    weekly_focus_target_minutes: Mapped[int] = mapped_column(Integer(), nullable=False, server_default='150')
    pomodoro_minutes: Mapped[int] = mapped_column(Integer(), nullable=False, server_default='25')
    short_break_minutes: Mapped[int] = mapped_column(Integer(), nullable=False, server_default='5')
    long_break_minutes: Mapped[int] = mapped_column(Integer(), nullable=False, server_default='15')
    auto_start_break: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=false())
    sound_enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=true())
    default_task_minutes: Mapped[int] = mapped_column(Integer(), nullable=False, server_default='30')
    conflict_alert_enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=true())
    theme_mode: Mapped[str] = mapped_column(String(12), nullable=False, server_default='system')
    ui_density: Mapped[str] = mapped_column(String(16), nullable=False, server_default='comfortable')
    notify_before_class_minutes: Mapped[int] = mapped_column(Integer(), nullable=False, server_default='15')
    notify_ddl_enabled: Mapped[bool] = mapped_column(Boolean(), nullable=False, server_default=true())
    default_rag_scope: Mapped[str] = mapped_column(String(16), nullable=False, server_default='all')
    web_search_policy: Mapped[str] = mapped_column(String(16), nullable=False, server_default='ask')
    answer_style: Mapped[str] = mapped_column(String(16), nullable=False, server_default='concise')
    version: Mapped[int] = mapped_column(Integer(), nullable=False, server_default='1')
    sync_seq: Mapped[int] = mapped_column(BigInteger(), nullable=False, server_default='0')
    updated_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, server_default=text('CURRENT_TIMESTAMP'))


class UserLlmSetting(Base):
    __tablename__ = "user_llm_setting"
    __table_args__ = (CheckConstraint("mode IN ('byok','local_gateway','mock')", name='ck_user_llm_setting_mode'),)
    id: Mapped[int] = mapped_column(Integer(), Identity(always=False), primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer(), ForeignKey('user.id', ondelete='CASCADE'), unique=True, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default='mock')
    provider_preset: Mapped[str] = mapped_column(String(32), nullable=False, server_default='deepseek')
    base_url: Mapped[str] = mapped_column(String(300), nullable=False, server_default='')
    model_name: Mapped[str] = mapped_column(String(120), nullable=False, server_default='')
    api_key_ciphertext: Mapped[str] = mapped_column(Text(), nullable=False, server_default='')
    api_key_nonce: Mapped[str] = mapped_column(String(64), nullable=False, server_default='')
    key_version: Mapped[int] = mapped_column(Integer(), nullable=False, server_default='1')
    api_key_mask: Mapped[str] = mapped_column(String(32), nullable=False, server_default='')
    updated_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, server_default=text('CURRENT_TIMESTAMP'))


class SyncOpLog(Base):
    __tablename__ = "sync_op_log"
    user_id: Mapped[int] = mapped_column(Integer(), ForeignKey('user.id', ondelete='CASCADE'), nullable=False, primary_key=True)
    op_id: Mapped[str] = mapped_column(String(36), nullable=False, primary_key=True)
    entity: Mapped[str] = mapped_column(String(32), nullable=False)
    client_uuid: Mapped[str] = mapped_column(String(36), nullable=False)
    applied_at: Mapped[datetime] = mapped_column(DateTime(), nullable=False, server_default=text('CURRENT_TIMESTAMP'))
    result_json: Mapped[str] = mapped_column(Text(), nullable=False, server_default='{}')


class DocumentSection(Base):
    __tablename__ = "document_section"
    __table_args__ = (UniqueConstraint("version_id", "section_index", name="uq_section_index"),)

    id: Mapped[int] = mapped_column(Integer, Identity(always=False), primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("document_version.id", ondelete="CASCADE"), nullable=False, index=True)
    section_index: Mapped[int] = mapped_column(Integer, nullable=False)
    heading_path: Mapped[str] = mapped_column(String(400), nullable=False, server_default="")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    locator_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


class DocumentCrossRef(Base):
    __tablename__ = "document_cross_ref"
    __table_args__ = (UniqueConstraint("from_chunk_id", "target_doc_title", "target_article", "relation", name="uq_cross_ref_edge"),)

    id: Mapped[int] = mapped_column(Integer, Identity(always=False), primary_key=True)
    from_version_id: Mapped[int] = mapped_column(ForeignKey("document_version.id", ondelete="CASCADE"), nullable=False, index=True)
    from_chunk_id: Mapped[int] = mapped_column(ForeignKey("document_chunk.id", ondelete="CASCADE"), nullable=False, index=True)
    school_id: Mapped[int | None] = mapped_column(ForeignKey("school.id", ondelete="SET NULL"), nullable=True, index=True)
    target_doc_title: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    target_article: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    relation: Mapped[str] = mapped_column(String(32), nullable=False, server_default="cites")
    resolved_doc_id: Mapped[int | None] = mapped_column(ForeignKey("document.id", ondelete="SET NULL"), nullable=True, index=True)
    resolved_version_id: Mapped[int | None] = mapped_column(ForeignKey("document_version.id", ondelete="SET NULL"), nullable=True)
    resolved_chunk_id: Mapped[int | None] = mapped_column(ForeignKey("document_chunk.id", ondelete="SET NULL"), nullable=True)


class RetrievalTicketUse(Base):
    __tablename__ = "retrieval_ticket_use"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversation.id", ondelete="CASCADE"), nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    used_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)


class UserNotification(Base):
    __tablename__ = "user_notification"
    __table_args__ = (
        CheckConstraint("kind IN ('ddl_due','class_soon','community_reply','campus_doc','system')",
                        name="ck_user_notification_kind"),
        UniqueConstraint("user_id", "dedup_key", name="uq_user_notification_dedup"),
        Index("ix_user_notification_user_read_id", "user_id", "is_read", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(always=False), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    body: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")
    link_path: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    meta_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP"))


class PersonalWikiPage(Base):
    __tablename__ = "personal_wiki_page"
    __table_args__ = (
        CheckConstraint("status IN ('fresh','stale','edited')", name="ck_personal_wiki_page_status"),
        CheckConstraint("delete_reason IN ('','user_delete','doc_delete','privacy_purge')", name="ck_personal_wiki_page_delete_reason"),
        UniqueConstraint("owner_id", "client_uuid", name="uq_personal_wiki_page_owner_uuid"),
        Index("ix_personal_wiki_page_owner_slug_active", "owner_id", "slug", unique=True,
              sqlite_where=text("deleted_at IS NULL"), postgresql_where=text("deleted_at IS NULL")),
        Index("ix_personal_wiki_page_owner_sync", "owner_id", "sync_seq", "id"),
    )
    id: Mapped[int] = mapped_column(Integer, Identity(always=False), primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    client_uuid: Mapped[str] = mapped_column(String(36), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False, server_default="课程笔记")
    body_md: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    backlinks_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="fresh")
    has_user_edits: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    compiled_candidate_md: Mapped[str | None] = mapped_column(Text, nullable=True)
    compiled_candidate_meta_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    sync_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP"))
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    delete_reason: Mapped[str] = mapped_column(String(16), nullable=False, server_default="")


class PersonalWikiSource(Base):
    __tablename__ = "personal_wiki_source"
    __table_args__ = (
        Index("ix_personal_wiki_source_owner_doc", "owner_id", "document_id"),
        Index("ix_personal_wiki_source_version", "version_id"),
    )
    wiki_page_id: Mapped[int] = mapped_column(ForeignKey("personal_wiki_page.id", ondelete="CASCADE"), primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id", ondelete="CASCADE"), primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    version_id: Mapped[int] = mapped_column(ForeignKey("document_version.id", ondelete="CASCADE"), nullable=False)
    file_hash_snapshot: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    parser_version_snapshot: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP"))


class WikiCompileTask(Base):
    __tablename__ = "wiki_compile_task"
    __table_args__ = (
        CheckConstraint("status IN ('queued','running','succeeded','failed','dead_letter','canceled')", name="ck_wiki_compile_task_status"),
        CheckConstraint("attempt BETWEEN 0 AND 3 AND llm_calls_used BETWEEN 0 AND 3 AND repair_attempts BETWEEN 0 AND 1", name="ck_wiki_compile_task_budget"),
        UniqueConstraint("owner_id", "idempotency_key", name="uq_wiki_compile_task_owner_idem"),
        Index("ix_wiki_compile_task_owner_status", "owner_id", "status", "id"),
        Index("ix_wiki_compile_task_reap", "status", "lease_expires_at", "next_retry_at", "updated_at"),
    )
    id: Mapped[int] = mapped_column(Integer, Identity(always=False), primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    stage: Mapped[str] = mapped_column(String(24), nullable=False, server_default="queued")
    progress: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    llm_calls_used: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    repair_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    source_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False)
    input_snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    options_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    provider_mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="mock")
    model_name: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    prompt_version: Mapped[str] = mapped_column(String(16), nullable=False, server_default="v1")
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False, server_default="v1")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(String(300), nullable=True)
    result_summary_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP"))
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP"))


class FeedShare(Base):
    __tablename__ = "feed_share"
    __table_args__ = (
        CheckConstraint("scope IN ('campus','national')", name="ck_feed_share_scope"),
        UniqueConstraint("message_id", name="uq_feed_share_message"),
        UniqueConstraint("owner_id", "checkin_id", "scope", "share_version", name="uq_feed_share_owner_checkin_ver"),
        Index("ix_feed_share_active_unique", "owner_id", "checkin_id", "scope", unique=True,
              sqlite_where=text("retracted_at IS NULL AND hidden_at IS NULL AND checkin_id IS NOT NULL"),
              postgresql_where=text("retracted_at IS NULL AND hidden_at IS NULL AND checkin_id IS NOT NULL")),
        Index("ix_feed_share_owner_active", "owner_id", "retracted_at", "hidden_at"),
    )
    id: Mapped[int] = mapped_column(Integer, Identity(always=False), primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("chat_message.id", ondelete="CASCADE"), nullable=False)
    checkin_id: Mapped[int | None] = mapped_column(ForeignKey("daily_checkin.id", ondelete="SET NULL"), nullable=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    share_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    anonymous: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    retracted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP"))


class CitationClickLog(Base):
    __tablename__ = "citation_click_log"
    __table_args__ = (
        UniqueConstraint("citation_id", "user_id", name="uq_citation_click_cit_user"),
        Index("ix_citation_click_msg_time", "answer_message_id", "clicked_at"),
        Index("ix_citation_click_user_time", "user_id", "clicked_at"),
    )
    id: Mapped[int] = mapped_column(Integer, Identity(always=False), primary_key=True)
    citation_id: Mapped[int] = mapped_column(ForeignKey("message_citation.id", ondelete="CASCADE"), nullable=False)
    answer_message_id: Mapped[int] = mapped_column(ForeignKey("message.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    clicked_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP"))


class EvalCandidate(Base):
    __tablename__ = "eval_candidate"
    __table_args__ = (
        CheckConstraint("status IN ('draft','needs_review','labelled','approved','exporting','export_failed','exported','rejected','retracted')", name="ck_eval_candidate_status"),
        CheckConstraint("source_type IN ('feedback','knowledge_gap','manual')", name="ck_eval_candidate_source_type"),
        CheckConstraint("expected_status IN ('','answered','refused','clarify')", name="ck_eval_candidate_expected_status"),
        UniqueConstraint("school_scope_id", "dedup_key", name="uq_eval_candidate_scope_dedup"),
        Index("ix_eval_candidate_status_created", "status", "created_at"),
        Index("ix_eval_candidate_school_status", "school_scope_id", "status"),
        Index("ix_eval_candidate_export_batch", "export_batch"),
        Index("ix_eval_candidate_source_user_id", "source_user_id"),
        Index("ix_eval_candidate_source_message_id", "source_message_id"),
        Index("ix_eval_candidate_source_feedback_id", "source_feedback_id"),
    )
    id: Mapped[int] = mapped_column(Integer, Identity(always=False), primary_key=True)
    school_id: Mapped[int | None] = mapped_column(ForeignKey("school.id", ondelete="SET NULL"), nullable=True)
    school_scope_id: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    source_type: Mapped[str] = mapped_column(String(24), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(128), nullable=False, server_default="")
    source_user_id: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    source_message_id: Mapped[int | None] = mapped_column(ForeignKey("message.id", ondelete="SET NULL"), nullable=True)
    source_feedback_id: Mapped[int | None] = mapped_column(ForeignKey("feedback.id", ondelete="SET NULL"), nullable=True)
    question_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_question: Mapped[str] = mapped_column(String(512), nullable=False)
    bad_answer_redacted: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    retrieval_meta_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    reason_code: Mapped[str] = mapped_column(String(48), nullable=False, server_default="")
    issue_type: Mapped[str] = mapped_column(String(24), nullable=False, server_default="")
    status: Mapped[str] = mapped_column(String(24), nullable=False, server_default="draft")
    expected_status: Mapped[str] = mapped_column(String(24), nullable=False, server_default="")
    expected_reason_code: Mapped[str] = mapped_column(String(48), nullable=False, server_default="")
    golden_answer: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    gold_evidence_keys_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    tags_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    redaction_version: Mapped[str] = mapped_column(String(16), nullable=False, server_default="v1")
    redaction_report_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="{}")
    dedup_key: Mapped[str] = mapped_column(String(64), nullable=False)
    occurrence_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    sources_json: Mapped[str] = mapped_column(Text, nullable=False, server_default="[]")
    reject_reason: Mapped[str] = mapped_column(String(300), nullable=False, server_default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    exported_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    export_batch: Mapped[str | None] = mapped_column(String(64), nullable=True)
    export_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    export_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    export_error: Mapped[str] = mapped_column(String(300), nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP"))
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP"))


# Module-level registration preserves every approved existing ORM class AST.
Index("uq_chat_message_room_seq", ChatMessage.room_id, ChatMessage.room_seq, unique=True)
Index("uq_room_event_room_seq", RoomEvent.room_id, RoomEvent.seq, unique=True)
Index("uq_chat_room_school_kind", ChatRoom.school_id, ChatRoom.room_kind, unique=True,
      sqlite_where=text("school_id IS NOT NULL"), postgresql_where=text("school_id IS NOT NULL"))
Index("uq_chat_room_national_kind", ChatRoom.room_kind, unique=True,
      sqlite_where=text("school_id IS NULL AND room_kind IN ('national','national_feed')"),
      postgresql_where=text("school_id IS NULL AND room_kind IN ('national','national_feed')"))
