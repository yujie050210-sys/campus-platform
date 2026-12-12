"""Versioned graduation and degree requirements bound to campus sources."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_academic_graduation_rules"
down_revision = "0006_academic_source_provenance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "academic_graduation_rule",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("department", sa.String(64), nullable=False),
        sa.Column("grade", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("source_version_id", sa.Integer(), sa.ForeignKey("document_version.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("rule_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("department", "grade", "kind", "version_no", name="uq_academic_graduation_rule_version"),
        sa.CheckConstraint("kind IN ('graduation','degree')", name="ck_academic_graduation_rule_kind"),
        sa.CheckConstraint("version_no >= 1", name="ck_academic_graduation_rule_version"),
        sa.CheckConstraint("status IN ('published','superseded','withdrawn')", name="ck_academic_graduation_rule_status"),
    )
    op.create_index(
        "uq_academic_graduation_rule_published", "academic_graduation_rule",
        ["department", "grade", "kind"], unique=True,
        sqlite_where=sa.text("status = 'published'"),
        postgresql_where=sa.text("status = 'published'"),
    )


def downgrade() -> None:
    op.drop_table("academic_graduation_rule")
