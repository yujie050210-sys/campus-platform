"""Personal track targets and source-bound campus school rules."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_track_targets"
down_revision = "0007_academic_graduation_rules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "track_target",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("track_kind", sa.String(16), nullable=False),
        sa.Column("target_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("user_id", "track_kind", name="uq_track_target_user_kind"),
        sa.CheckConstraint("track_kind IN ('kaoyan','competition','cert')", name="ck_track_target_kind"),
    )
    op.create_index("ix_track_target_user_id", "track_target", ["user_id"])
    op.create_table(
        "track_school_rule",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("school_name", sa.String(120), nullable=False),
        sa.Column("major_name", sa.String(120), nullable=False),
        sa.Column("exam_subject", sa.String(120), nullable=False),
        sa.Column("retest_line", sa.Integer(), nullable=True),
        sa.Column("admission_ratio", sa.String(32), nullable=True),
        sa.Column("source_version_id", sa.Integer(), sa.ForeignKey("document_version.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("track_school_rule")
    op.drop_table("track_target")
