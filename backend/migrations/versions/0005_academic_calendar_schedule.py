"""B09-2 public academic calendar, events and campus bell schedules.

Revision ID: 0005_academic_calendar_schedule
Revises: 0004_academic_import
Create Date: 2026-11-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_academic_calendar_schedule"
down_revision = "0004_academic_import"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "academic_term_calendar",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("term", sa.String(32), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("total_weeks", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("term", name="uq_academic_term_calendar_term"),
        sa.CheckConstraint("total_weeks BETWEEN 1 AND 30", name="ck_academic_term_calendar_total_weeks"),
    )
    op.create_table(
        "academic_calendar_event",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("term", sa.String(32), nullable=False),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("label", sa.String(100), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("term", "event_date", name="uq_academic_calendar_event_term_date"),
        sa.CheckConstraint("kind IN ('holiday', 'suspension')", name="ck_academic_calendar_event_kind"),
    )
    op.create_table(
        "academic_bell_schedule",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("campus", sa.String(64), nullable=False),
        sa.Column("section_no", sa.Integer(), nullable=False),
        sa.Column("start_time", sa.String(5), nullable=False),
        sa.Column("end_time", sa.String(5), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("campus", "section_no", name="uq_academic_bell_schedule_campus_section"),
        sa.CheckConstraint("section_no BETWEEN 1 AND 16", name="ck_academic_bell_schedule_section_no"),
    )
    op.add_column("course_meeting", sa.Column("campus", sa.String(64), nullable=True))


def downgrade() -> None:
    # SQLite >= 3.35 supports DROP COLUMN. Campus values are intentionally lost.
    op.drop_column("course_meeting", "campus")
    op.drop_table("academic_bell_schedule")
    op.drop_table("academic_calendar_event")
    op.drop_table("academic_term_calendar")
