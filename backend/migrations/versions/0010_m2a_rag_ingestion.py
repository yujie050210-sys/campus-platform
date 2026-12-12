"""M2-A parent sections, child spans, references and parser version."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010_m2a_rag_ingestion"
down_revision = "0009_m1_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "document_section",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), primary_key=True),
        sa.Column("version_id", sa.Integer(), sa.ForeignKey("document_version.id", ondelete="CASCADE"), nullable=False),
        sa.Column("section_index", sa.Integer(), nullable=False),
        sa.Column("heading_path", sa.String(400), nullable=False, server_default=""),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("locator_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("version_id", "section_index", name="uq_section_index"),
    )
    op.create_index("ix_document_section_version_id", "document_section", ["version_id"])
    if op.get_bind().dialect.name == "sqlite":
        op.execute('ALTER TABLE "document_chunk" ADD COLUMN section_id INTEGER REFERENCES document_section (id) ON DELETE SET NULL')
    else:
        op.add_column("document_chunk", sa.Column("section_id", sa.Integer(), sa.ForeignKey("document_section.id", name="fk_document_chunk_section_id", ondelete="SET NULL"), nullable=True))
    op.create_index("ix_document_chunk_section_id", "document_chunk", ["section_id"])
    op.add_column("document_chunk", sa.Column("span_start", sa.Integer(), nullable=True))
    op.add_column("document_chunk", sa.Column("span_end", sa.Integer(), nullable=True))
    op.add_column("document_version", sa.Column("parser_version", sa.String(32), nullable=False, server_default="v1"))
    op.create_table(
        "document_cross_ref",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), primary_key=True),
        sa.Column("from_version_id", sa.Integer(), sa.ForeignKey("document_version.id", ondelete="CASCADE"), nullable=False),
        sa.Column("from_chunk_id", sa.Integer(), sa.ForeignKey("document_chunk.id", ondelete="CASCADE"), nullable=False),
        sa.Column("school_id", sa.Integer(), sa.ForeignKey("school.id", ondelete="SET NULL"), nullable=True),
        sa.Column("target_doc_title", sa.String(200), nullable=False, server_default=""),
        sa.Column("target_article", sa.String(64), nullable=False, server_default=""),
        sa.Column("relation", sa.String(32), nullable=False, server_default="cites"),
        sa.Column("resolved_doc_id", sa.Integer(), sa.ForeignKey("document.id", ondelete="SET NULL"), nullable=True),
        sa.Column("resolved_version_id", sa.Integer(), sa.ForeignKey("document_version.id", ondelete="SET NULL"), nullable=True),
        sa.Column("resolved_chunk_id", sa.Integer(), sa.ForeignKey("document_chunk.id", ondelete="SET NULL"), nullable=True),
        sa.UniqueConstraint("from_chunk_id", "target_doc_title", "target_article", "relation", name="uq_cross_ref_edge"),
    )
    for column in ("from_version_id", "from_chunk_id", "school_id", "resolved_doc_id"):
        op.create_index(f"ix_document_cross_ref_{column}", "document_cross_ref", [column])


def downgrade() -> None:
    op.drop_table("document_cross_ref")
    op.drop_index("ix_document_chunk_section_id", table_name="document_chunk")
    for column in ("span_end", "span_start", "section_id"):
        op.drop_column("document_chunk", column)
    op.drop_column("document_version", "parser_version")
    op.drop_table("document_section")
