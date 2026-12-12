"""B08-B1 academic import foundation: five tables.

Revision ID: 0004_academic_import
Revises: 0003_task_planned_start_time
Create Date: 2026-11-18
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_academic_import"
down_revision = "0003_task_planned_start_time"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "academic_import_batch",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("source_profile", sa.String(32), nullable=False),
        sa.Column("source_format", sa.String(8), nullable=False),
        sa.Column("term", sa.String(32), nullable=False),
        sa.Column("scope", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("preview_hash", sa.String(64), nullable=False),
        sa.Column("adapter_version", sa.String(16), nullable=False),
        sa.Column("base_revision", sa.Integer(), nullable=False),
        sa.Column("result_revision", sa.Integer(), nullable=True),
        sa.Column("identity_status", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_academic_import_batch_user_status",
        "academic_import_batch",
        ["user_id", "status"],
    )
    op.create_index(
        "uq_academic_import_batch_committed_scope",
        "academic_import_batch",
        ["user_id", "kind", "term", "scope"],
        unique=True,
        sqlite_where=sa.text("status = 'committed'"),
        postgresql_where=sa.text("status = 'committed'"),
    )

    op.create_table(
        "academic_import_record",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "batch_id",
            sa.Integer(),
            sa.ForeignKey("academic_import_batch.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("row_ref", sa.Text(), nullable=False),
        sa.Column("record_key", sa.Text(), nullable=False),
        sa.UniqueConstraint("batch_id", "record_key", name="uq_academic_import_record_key"),
    )

    op.create_table(
        "course_meeting",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("term", sa.String(32), nullable=False),
        sa.Column("course_name", sa.String(200), nullable=False),
        sa.Column("teacher", sa.String(100), nullable=True),
        sa.Column("location", sa.String(200), nullable=True),
        sa.Column("weekday", sa.Integer(), nullable=False),
        sa.Column("section_start", sa.Integer(), nullable=False),
        sa.Column("section_end", sa.Integer(), nullable=False),
        sa.Column("weeks_csv", sa.Text(), nullable=False),
        sa.Column(
            "source_batch_id",
            sa.Integer(),
            sa.ForeignKey("academic_import_batch.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "user_id",
            "term",
            "course_name",
            "weekday",
            "section_start",
            "weeks_csv",
            name="uq_course_meeting_identity",
        ),
        sa.CheckConstraint("weekday BETWEEN 1 AND 7", name="ck_course_meeting_weekday"),
        sa.CheckConstraint("section_start BETWEEN 1 AND 16", name="ck_course_meeting_section_start"),
        sa.CheckConstraint("section_end BETWEEN 1 AND 16", name="ck_course_meeting_section_end"),
        sa.CheckConstraint("section_start <= section_end", name="ck_course_meeting_section_order"),
    )

    op.create_table(
        "grade_attempt",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("term", sa.String(32), nullable=False),
        sa.Column("course_name", sa.String(200), nullable=False),
        sa.Column("course_kind", sa.String(32), nullable=True),
        sa.Column("credit", sa.Numeric(4, 2), nullable=True),
        sa.Column("score_raw", sa.Text(), nullable=False),
        sa.Column("score_numeric", sa.Numeric(6, 2), nullable=True),
        sa.Column("gpa", sa.Numeric(4, 2), nullable=True),
        sa.Column("attempt_key", sa.String(64), nullable=False),
        sa.Column(
            "source_batch_id",
            sa.Integer(),
            sa.ForeignKey("academic_import_batch.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "user_id", "term", "course_name", "attempt_key", name="uq_grade_attempt_identity"
        ),
        sa.CheckConstraint(
            "credit IS NULL OR (credit >= 0 AND credit <= 30)", name="ck_grade_attempt_credit"
        ),
    )

    op.create_table(
        "academic_import_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "batch_id",
            sa.Integer(),
            sa.ForeignKey("academic_import_batch.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("reason_code", sa.String(48), nullable=True),
        sa.Column("record_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_academic_import_audit_user_created",
        "academic_import_audit",
        ["user_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_academic_import_audit_user_created", table_name="academic_import_audit")
    op.drop_table("academic_import_audit")
    op.drop_table("grade_attempt")
    op.drop_table("course_meeting")
    op.drop_table("academic_import_record")
    op.drop_index("uq_academic_import_batch_committed_scope", table_name="academic_import_batch")
    op.drop_index("ix_academic_import_batch_user_status", table_name="academic_import_batch")
    op.drop_table("academic_import_batch")
