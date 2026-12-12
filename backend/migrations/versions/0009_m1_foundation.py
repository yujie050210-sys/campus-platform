"""M1-A dual-engine school, preference, BYOK and sync schema foundation."""
from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "0009_m1_foundation"
down_revision = "0008_track_targets"
branch_labels = None
depends_on = None

SCHOOL_TABLES = ("user", "document", "chat_room", "academic_graduation_rule",
                 "academic_term_calendar", "academic_bell_schedule")
SYNC_TABLES = ("study_plan", "study_task", "focus_session", "daily_checkin")


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    school = op.create_table(
        "school",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("code", sa.String(16), unique=True, nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("province", sa.String(32), nullable=False, server_default=""),
        sa.Column("city", sa.String(32), nullable=False, server_default=""),
        sa.Column("email_domain", sa.String(64), nullable=False, server_default=""),
        sa.Column("has_campus_kb", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("default_period_times_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_school_name", "school", ["name"])
    op.create_table(
        "user_preference",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), unique=True, nullable=False),
        sa.Column("current_term", sa.String(32), nullable=False, server_default=""),
        sa.Column("term_start_monday", sa.Date(), nullable=True),
        sa.Column("gpa_scale", sa.String(8), nullable=False, server_default="4.0"),
        sa.Column("custom_period_times_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("weekly_focus_target_minutes", sa.Integer(), nullable=False, server_default="150"),
        sa.Column("pomodoro_minutes", sa.Integer(), nullable=False, server_default="25"),
        sa.Column("short_break_minutes", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("long_break_minutes", sa.Integer(), nullable=False, server_default="15"),
        sa.Column("auto_start_break", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sound_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("default_task_minutes", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("conflict_alert_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("theme_mode", sa.String(12), nullable=False, server_default="system"),
        sa.Column("ui_density", sa.String(16), nullable=False, server_default="comfortable"),
        sa.Column("notify_before_class_minutes", sa.Integer(), nullable=False, server_default="15"),
        sa.Column("notify_ddl_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("default_rag_scope", sa.String(16), nullable=False, server_default="all"),
        sa.Column("web_search_policy", sa.String(16), nullable=False, server_default="ask"),
        sa.Column("answer_style", sa.String(16), nullable=False, server_default="concise"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("sync_seq", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_table(
        "user_llm_setting",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), unique=True, nullable=False),
        sa.Column("mode", sa.String(16), nullable=False, server_default="mock"),
        sa.Column("provider_preset", sa.String(32), nullable=False, server_default="deepseek"),
        sa.Column("base_url", sa.String(300), nullable=False, server_default=""),
        sa.Column("model_name", sa.String(120), nullable=False, server_default=""),
        sa.Column("api_key_ciphertext", sa.Text(), nullable=False, server_default=""),
        sa.Column("api_key_nonce", sa.String(64), nullable=False, server_default=""),
        sa.Column("key_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("api_key_mask", sa.String(32), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.CheckConstraint("mode IN ('byok','local_gateway','mock')", name="ck_user_llm_setting_mode"),
    )
    op.create_table(
        "sync_op_log",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("op_id", sa.String(36), nullable=False),
        sa.Column("entity", sa.String(32), nullable=False),
        sa.Column("client_uuid", sa.String(36), nullable=False),
        sa.Column("applied_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("result_json", sa.Text(), nullable=False, server_default="{}"),
        sa.PrimaryKeyConstraint("user_id", "op_id"),
    )

    def add_school_fk(table: str) -> None:
        if dialect == "postgresql":
            op.add_column(table, sa.Column(
                "school_id", sa.Integer(),
                sa.ForeignKey("school.id", name=f"fk_{table}_school_id", ondelete="SET NULL"),
                nullable=True,
            ))
        else:
            op.execute(f'ALTER TABLE "{table}" ADD COLUMN school_id INTEGER REFERENCES school (id) ON DELETE SET NULL')
        op.create_index(f"ix_{table}_school_id", table, ["school_id"])

    for table in SCHOOL_TABLES:
        add_school_fk(table)
    for column in (
        sa.Column("major", sa.String(64), nullable=False, server_default=""),
        sa.Column("graduation_year", sa.Integer(), nullable=True),
        sa.Column("school_verified_type", sa.String(24), nullable=False, server_default="self_selected"),
        sa.Column("school_changed_at", sa.DateTime(), nullable=True),
        sa.Column("target_track", sa.String(24), nullable=False, server_default=""),
    ):
        op.add_column("user", column)
    op.add_column("chat_room", sa.Column("room_kind", sa.String(24), nullable=False, server_default="campus"))
    for table in SYNC_TABLES:
        op.add_column(table, sa.Column("client_uuid", sa.String(36), nullable=True))
        op.add_column(table, sa.Column("deleted_at", sa.DateTime(), nullable=True))
        op.add_column(table, sa.Column("sync_seq", sa.BigInteger(), nullable=False, server_default="0"))
        op.create_index(f"ix_{table}_client_uuid", table, ["client_uuid"])
        op.create_index(f"ix_{table}_sync_seq", table, ["sync_seq"])
    op.add_column("study_task", sa.Column("kind", sa.String(16), nullable=False, server_default="task"))
    op.add_column("study_task", sa.Column("due_at", sa.DateTime(), nullable=True))
    duplicates = op.get_bind().execute(sa.text(
        "SELECT conversation_id, request_id FROM message WHERE role='assistant' "
        "GROUP BY 1,2 HAVING COUNT(*)>1"
    )).fetchone()
    if duplicates:
        raise RuntimeError("message 存在重复 assistant request，拒绝创建唯一索引")
    op.create_index(
        "uq_message_assistant_request", "message", ["conversation_id", "request_id"],
        unique=True, sqlite_where=sa.text("role = 'assistant'"),
        postgresql_where=sa.text("role = 'assistant'"),
    )
    seed = json.loads((Path(__file__).resolve().parents[1] / "seeds" / "schools_v1.json").read_text(encoding="utf-8"))
    op.bulk_insert(school, [dict(item, has_campus_kb=item["name"] == "重庆文理学院") for item in seed["items"]])
    op.execute('UPDATE "user" SET school_id=3442 WHERE school_id IS NULL')
    op.execute("UPDATE document SET school_id=3442 WHERE scope='campus' AND school_id IS NULL")
    for table in ("chat_room", "academic_term_calendar", "academic_bell_schedule", "academic_graduation_rule"):
        op.execute(f'UPDATE "{table}" SET school_id=3442 WHERE school_id IS NULL')
    for table in SYNC_TABLES:
        rows = op.get_bind().execute(sa.text(f'SELECT id FROM "{table}" WHERE client_uuid IS NULL')).fetchall()
        for (row_id,) in rows:
            op.get_bind().execute(sa.text(f'UPDATE "{table}" SET client_uuid=:value WHERE id=:id'), {"value": str(uuid4()), "id": row_id})


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    op.drop_index("uq_message_assistant_request", table_name="message")
    for table in SCHOOL_TABLES:
        op.drop_index(f"ix_{table}_school_id", table_name=table)
    for table in SYNC_TABLES:
        op.drop_index(f"ix_{table}_client_uuid", table_name=table)
        op.drop_index(f"ix_{table}_sync_seq", table_name=table)
    for table in SCHOOL_TABLES:
        if dialect == "postgresql":
            op.drop_column(table, "school_id")
        else:
            op.execute(f'ALTER TABLE "{table}" DROP COLUMN school_id')
    for column in ("major", "graduation_year", "school_verified_type", "school_changed_at", "target_track"):
        op.drop_column("user", column)
    op.drop_column("chat_room", "room_kind")
    for table in SYNC_TABLES:
        for column in ("client_uuid", "deleted_at", "sync_seq"):
            op.drop_column(table, column)
    for column in ("kind", "due_at"):
        op.drop_column("study_task", column)
    for table in ("sync_op_log", "user_llm_setting", "user_preference", "school"):
        op.drop_table(table)
