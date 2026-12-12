"""Academic import byte provenance.

Revision ID: 0006_academic_source_provenance
Revises: 0005_academic_calendar_schedule
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_academic_source_provenance"
down_revision = "0005_academic_calendar_schedule"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("academic_import_batch", sa.Column("source_file_sha256", sa.String(64), nullable=True))
    op.add_column("academic_import_batch", sa.Column("source_file_name", sa.String(255), nullable=True))


def downgrade() -> None:
    op.drop_column("academic_import_batch", "source_file_name")
    op.drop_column("academic_import_batch", "source_file_sha256")
