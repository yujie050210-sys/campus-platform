"""冻结基线：26 张业务表的初始 DDL。

Revision ID: 0001_baseline
Revises:
Create Date: 2026-11-15

本文件是**冻结的历史**：DDL 全部显式写出，绝不引用 ``Base``、``app.db.models``
或任何在运行时可能变化的 metadata。创建顺序按真实外键依赖排列
（父表先于子表），保证 ``PRAGMA foreign_keys=ON`` 时也能一次建成。
新增字段属于未来 revision，不得回改本文件。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None



def upgrade() -> None:
    # ---- 根表：user / chat_room -------------------------------------------------
    op.create_table(
        "user",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("display_name", sa.String(length=64), nullable=False),
        sa.Column("department", sa.String(length=64), nullable=False),
        sa.Column("grade", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("username", name="uq_user_username"),
    )

    op.create_table(
        "chat_room",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("description", sa.String(length=200), nullable=False),
        sa.Column("is_open", sa.Boolean(), nullable=False),
        sa.Column("last_seq", sa.Integer(), nullable=False),
    )

    # ---- user 的直接子表 --------------------------------------------------------
    op.create_table(
        "user_session",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column("csrf_token", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("user_agent", sa.String(length=255), nullable=False),
        sa.Column("ip_hint", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name="fk_user_session_user_id", ondelete="CASCADE"),
        sa.UniqueConstraint("token_hash", name="uq_user_session_token_hash"),
    )
    op.create_index("ix_user_session_user_id", "user_session", ["user_id"])

    op.create_table(
        "mutation_record",
        sa.Column("key", sa.String(length=80), primary_key=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=48), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("result_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_mutation_record_user_id", "mutation_record", ["user_id"])

    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=True),
        sa.Column("detail_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_audit_log_actor_id", "audit_log", ["actor_id"])

    # ---- 学习计划 / 任务 / 专注 --------------------------------------------------
    op.create_table(
        "study_plan",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("daily_minutes", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["user.id"], name="fk_study_plan_owner_id", ondelete="CASCADE"),
    )
    op.create_index("ix_study_plan_owner_id", "study_plan", ["owner_id"])

    op.create_table(
        "study_task",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("plan_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("scheduled_date", sa.Date(), nullable=False),
        sa.Column("estimated_minutes", sa.Integer(), nullable=False),
        sa.Column("priority", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["user.id"], name="fk_study_task_owner_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["plan_id"], ["study_plan.id"], name="fk_study_task_plan_id", ondelete="SET NULL"),
    )
    op.create_index("ix_study_task_owner_id", "study_task", ["owner_id"])
    op.create_index("ix_study_task_plan_id", "study_task", ["plan_id"])
    op.create_index("ix_study_task_scheduled_date", "study_task", ["scheduled_date"])
    op.create_index("ix_task_owner_date", "study_task", ["owner_id", "scheduled_date"])

    op.create_table(
        "task_event",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["study_task.id"], name="fk_task_event_task_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_id"], ["user.id"], name="fk_task_event_owner_id", ondelete="CASCADE"),
    )
    op.create_index("ix_task_event_task_id", "task_event", ["task_id"])
    op.create_index("ix_task_event_owner_id", "task_event", ["owner_id"])
    op.create_index("ix_task_event_local_date", "task_event", ["local_date"])

    op.create_table(
        "focus_session",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("target_minutes", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("last_resumed_at", sa.DateTime(), nullable=True),
        sa.Column("accumulated_seconds", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("client_key", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["user.id"], name="fk_focus_session_owner_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["study_task.id"], name="fk_focus_session_task_id", ondelete="SET NULL"),
        sa.UniqueConstraint("client_key", name="uq_focus_session_client_key"),
    )
    op.create_index("ix_focus_session_owner_id", "focus_session", ["owner_id"])
    op.create_index("ix_focus_owner_status", "focus_session", ["owner_id", "status"])

    op.create_table(
        "focus_interval",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("session_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("start_at", sa.DateTime(), nullable=False),
        sa.Column("end_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["focus_session.id"], name="fk_focus_interval_session_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_id"], ["user.id"], name="fk_focus_interval_owner_id", ondelete="CASCADE"),
    )
    op.create_index("ix_focus_interval_session_id", "focus_interval", ["session_id"])
    op.create_index("ix_focus_interval_owner_id", "focus_interval", ["owner_id"])

    op.create_table(
        "daily_checkin",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("share_note", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name="fk_daily_checkin_user_id", ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", "local_date", name="uq_checkin_user_day"),
    )
    op.create_index("ix_daily_checkin_user_id", "daily_checkin", ["user_id"])
    op.create_index("ix_daily_checkin_local_date", "daily_checkin", ["local_date"])

    # ---- 文档 / 版本 / 分块 / 入库 ----------------------------------------------
    op.create_table(
        "document",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=True),
        sa.Column("is_demo", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["user.id"], name="fk_document_owner_id", ondelete="CASCADE"),
    )
    op.create_index("ix_document_owner_id", "document", ["owner_id"])
    op.create_index("ix_document_scope", "document", ["scope"])

    op.create_table(
        "document_version",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("file_path", sa.String(length=500), nullable=False),
        sa.Column("file_hash", sa.String(length=64), nullable=False),
        sa.Column("file_type", sa.String(length=16), nullable=False),
        sa.Column("publisher", sa.String(length=120), nullable=False),
        sa.Column("source_url", sa.String(length=500), nullable=False),
        sa.Column("published_at", sa.Date(), nullable=True),
        sa.Column("effective_at", sa.Date(), nullable=True),
        sa.Column("expires_at", sa.Date(), nullable=True),
        sa.Column("departments_json", sa.Text(), nullable=False),
        sa.Column("grades_json", sa.Text(), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("embedding_dimension", sa.Integer(), nullable=False),
        sa.Column("build_state", sa.String(length=16), nullable=False),
        sa.Column("needs_ocr", sa.Boolean(), nullable=False),
        sa.Column("error_message", sa.String(length=500), nullable=False),
        sa.Column("withdraw_reason", sa.String(length=300), nullable=False),
        sa.Column("uploaded_by", sa.Integer(), nullable=True),
        sa.Column("is_demo", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], ["document.id"], name="fk_document_version_document_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uploaded_by"], ["user.id"], name="fk_document_version_uploaded_by", ondelete="SET NULL"),
        sa.UniqueConstraint("document_id", "version_no", name="uq_version_no"),
    )
    op.create_index("ix_document_version_document_id", "document_version", ["document_id"])
    op.create_index("ix_document_version_status", "document_version", ["status"])

    op.create_table(
        "document_chunk",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("version_id", sa.Integer(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("heading_path", sa.String(length=400), nullable=False),
        sa.Column("locator_json", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("embedding_json", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["version_id"], ["document_version.id"], name="fk_document_chunk_version_id", ondelete="CASCADE"),
        sa.UniqueConstraint("version_id", "chunk_index", name="uq_chunk_index"),
    )
    op.create_index("ix_document_chunk_version_id", "document_chunk", ["version_id"])

    op.create_table(
        "ingestion_task",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("version_id", sa.Integer(), nullable=False),
        sa.Column("stage", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("progress", sa.Float(), nullable=True),
        sa.Column("error_message", sa.String(length=500), nullable=False),
        sa.Column("lease_token", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["version_id"], ["document_version.id"], name="fk_ingestion_task_version_id", ondelete="CASCADE"),
    )
    op.create_index("ix_ingestion_task_version_id", "ingestion_task", ["version_id"])

    # ---- 会话 / 消息 / 引用 / 反馈 ----------------------------------------------
    op.create_table(
        "conversation",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_message_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name="fk_conversation_user_id", ondelete="CASCADE"),
    )
    op.create_index("ix_conversation_user_id", "conversation", ["user_id"])
    op.create_index("ix_conversation_scope", "conversation", ["scope"])

    op.create_table(
        "message",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("conversation_id", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("answer_status", sa.String(length=16), nullable=True),
        sa.Column("reason_code", sa.String(length=48), nullable=False),
        sa.Column("query_snapshot_json", sa.Text(), nullable=False),
        sa.Column("config_snapshot_json", sa.Text(), nullable=False),
        sa.Column("latency_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversation.id"], name="fk_message_conversation_id", ondelete="CASCADE"),
    )
    op.create_index("ix_message_conversation_id", "message", ["conversation_id"])
    op.create_index("ix_message_created_at", "message", ["created_at"])

    op.create_table(
        "message_citation",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("citation_no", sa.Integer(), nullable=False),
        sa.Column("chunk_id", sa.Integer(), nullable=False),
        sa.Column("version_id", sa.Integer(), nullable=False),
        sa.Column("quote_snapshot", sa.Text(), nullable=False),
        sa.Column("locator_snapshot", sa.Text(), nullable=False),
        sa.Column("title_snapshot", sa.String(length=200), nullable=False),
        sa.Column("publisher_snapshot", sa.String(length=120), nullable=False),
        sa.Column("version_no_snapshot", sa.Integer(), nullable=False),
        sa.Column("scope_snapshot", sa.String(length=16), nullable=False),
        sa.ForeignKeyConstraint(["message_id"], ["message.id"], name="fk_message_citation_message_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["chunk_id"], ["document_chunk.id"], name="fk_message_citation_chunk_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["version_id"], ["document_version.id"], name="fk_message_citation_version_id", ondelete="CASCADE"),
    )
    op.create_index("ix_message_citation_message_id", "message_citation", ["message_id"])

    op.create_table(
        "retrieval_record",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("chunk_id", sa.Integer(), nullable=False),
        sa.Column("build_id", sa.Integer(), nullable=True),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("raw_distance", sa.Float(), nullable=False),
        sa.Column("selected", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["message_id"], ["message.id"], name="fk_retrieval_record_message_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["chunk_id"], ["document_chunk.id"], name="fk_retrieval_record_chunk_id", ondelete="CASCADE"),
    )
    op.create_index("ix_retrieval_record_message_id", "retrieval_record", ["message_id"])

    op.create_table(
        "feedback",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("rating", sa.String(length=8), nullable=False),
        sa.Column("issue_type", sa.String(length=24), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("handler_id", sa.Integer(), nullable=True),
        sa.Column("resolution", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["message_id"], ["message.id"], name="fk_feedback_message_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name="fk_feedback_user_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["handler_id"], ["user.id"], name="fk_feedback_handler_id", ondelete="SET NULL"),
        sa.UniqueConstraint("message_id", "user_id", name="uq_feedback_message_user"),
    )
    op.create_index("ix_feedback_message_id", "feedback", ["message_id"])
    op.create_index("ix_feedback_user_id", "feedback", ["user_id"])

    # ---- 智能体动作 --------------------------------------------------------------
    op.create_table(
        "agent_run",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("conversation_id", sa.Integer(), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("intent", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("reply", sa.Text(), nullable=False),
        sa.Column("tools_json", sa.Text(), nullable=False),
        sa.Column("rounds", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name="fk_agent_run_user_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversation.id"], name="fk_agent_run_conversation_id", ondelete="SET NULL"),
    )
    op.create_index("ix_agent_run_user_id", "agent_run", ["user_id"])

    op.create_table(
        "agent_action",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("action_type", sa.String(length=32), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("summary", sa.String(length=300), nullable=False),
        sa.Column("preview_hash", sa.String(length=64), nullable=False),
        sa.Column("expected_version", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("result_json", sa.Text(), nullable=False),
        sa.Column("mutation_key", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["run_id"], ["agent_run.id"], name="fk_agent_action_run_id", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name="fk_agent_action_user_id", ondelete="CASCADE"),
        sa.UniqueConstraint("mutation_key", name="uq_agent_mutation"),
    )
    op.create_index("ix_agent_action_user_id", "agent_action", ["user_id"])

    # ---- 交流室 / 举报 / 限制 ----------------------------------------------------
    op.create_table(
        "chat_message",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("room_id", sa.Integer(), nullable=False),
        sa.Column("sender_id", sa.Integer(), nullable=False),
        sa.Column("client_message_id", sa.String(length=64), nullable=False),
        sa.Column("content", sa.String(length=2000), nullable=False),
        sa.Column("reply_to_id", sa.Integer(), nullable=True),
        sa.Column("room_seq", sa.Integer(), nullable=False),
        sa.Column("hidden", sa.Boolean(), nullable=False),
        sa.Column("hidden_reason", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["room_id"], ["chat_room.id"], name="fk_chat_message_room_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sender_id"], ["user.id"], name="fk_chat_message_sender_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reply_to_id"], ["chat_message.id"], name="fk_chat_message_reply_to_id", ondelete="SET NULL"),
        sa.UniqueConstraint("sender_id", "room_id", "client_message_id", name="uq_chat_client_msg"),
    )
    op.create_index("ix_chat_message_room_id", "chat_message", ["room_id"])
    op.create_index("ix_chat_message_sender_id", "chat_message", ["sender_id"])

    op.create_table(
        "room_event",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("room_id", sa.Integer(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["room_id"], ["chat_room.id"], name="fk_room_event_room_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["message_id"], ["chat_message.id"], name="fk_room_event_message_id", ondelete="SET NULL"),
    )
    op.create_index("ix_room_event_room_id", "room_event", ["room_id"])
    op.create_index("ix_room_event_seq", "room_event", ["seq"])

    op.create_table(
        "chat_report",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("reporter_id", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("handler_id", sa.Integer(), nullable=True),
        sa.Column("resolution", sa.String(length=300), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["message_id"], ["chat_message.id"], name="fk_chat_report_message_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reporter_id"], ["user.id"], name="fk_chat_report_reporter_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["handler_id"], ["user.id"], name="fk_chat_report_handler_id", ondelete="SET NULL"),
    )
    op.create_index("ix_chat_report_message_id", "chat_report", ["message_id"])

    op.create_table(
        "chat_restriction",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column("until", sa.DateTime(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], name="fk_chat_restriction_user_id", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["user.id"], name="fk_chat_restriction_created_by", ondelete="SET NULL"),
    )
    op.create_index("ix_chat_restriction_user_id", "chat_restriction", ["user_id"])


def downgrade() -> None:
    # 只按本 revision 自己的固定顺序删表；不反射、不依赖任何应用 metadata。
    for table in _DROP_ORDER:
        op.drop_table(table)


# 逆序（子表在前）——与 upgrade 的创建顺序严格互为逆操作。
_DROP_ORDER = [
    "chat_restriction",
    "chat_report",
    "room_event",
    "chat_message",
    "agent_action",
    "agent_run",
    "feedback",
    "retrieval_record",
    "message_citation",
    "message",
    "conversation",
    "ingestion_task",
    "document_chunk",
    "document_version",
    "document",
    "daily_checkin",
    "focus_interval",
    "focus_session",
    "task_event",
    "study_task",
    "study_plan",
    "audit_log",
    "mutation_record",
    "user_session",
    "chat_room",
    "user",
]
