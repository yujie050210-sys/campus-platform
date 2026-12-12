"""M2-B portable ticket state and PostgreSQL hybrid retrieval indexes."""
import json
import sqlalchemy as sa
from alembic import op

revision = "0011_m2b_hybrid_rag"
down_revision = "0010_m2a_rag_ingestion"
branch_labels = None
depends_on = None


def backfill_chunks(connection, batch_size=500):
    """Idempotent keyset batches; never materialize the historical corpus at once."""
    from app.rag.embedding import format_pgvector
    from app.rag.tokenizer import tokenize_for_fts
    last_id = -1
    while True:
        rows = connection.execute(sa.text(
            "SELECT id, embedding_json, content FROM document_chunk WHERE id > :last "
            "AND (embedding_vec IS NULL OR search_tsv IS NULL) ORDER BY id LIMIT :n"
        ), {"last": last_id, "n": min(500, batch_size)}).mappings().all()
        if not rows:
            break
        for row in rows:
            vector = json.loads(row["embedding_json"] or "[]")
            params = {"id": row["id"], "tokens": tokenize_for_fts(row["content"]),
                      "vec": format_pgvector(vector) if len(vector) == 256 else None}
            connection.execute(sa.text(
                "UPDATE document_chunk SET embedding_vec=COALESCE(embedding_vec, CAST(:vec AS vector)), "
                "search_tsv=COALESCE(search_tsv,to_tsvector('simple', :tokens)) WHERE id=:id"
            ), params)
        last_id = rows[-1]["id"]


def upgrade():
    op.add_column("document_version", sa.Column("embedding_model", sa.String(80), nullable=False,
                                                server_default="mock-hash-bigram-v1"))
    op.create_table(
        "retrieval_ticket_use",
        sa.Column("jti", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("conversation_id", sa.Integer(), sa.ForeignKey("conversation.id", ondelete="CASCADE"), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_retrieval_ticket_use_expires_at", "retrieval_ticket_use", ["expires_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        op.execute("ALTER TABLE document_chunk ADD COLUMN embedding_vec vector(256)")
        op.execute("ALTER TABLE document_chunk ADD COLUMN search_tsv tsvector")
        backfill_chunks(op.get_bind())
        op.execute("CREATE INDEX ix_chunk_vec_hnsw ON document_chunk USING hnsw "
                   "(embedding_vec vector_cosine_ops) WITH (m=16, ef_construction=64)")
        op.execute("CREATE INDEX ix_chunk_search_tsv ON document_chunk USING gin (search_tsv)")


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.drop_index("ix_chunk_search_tsv", table_name="document_chunk")
        op.drop_index("ix_chunk_vec_hnsw", table_name="document_chunk")
        op.drop_column("document_chunk", "search_tsv")
        op.drop_column("document_chunk", "embedding_vec")
        op.drop_column("document_version", "embedding_model")
    else:
        # Native DROP preserves the predecessor's sqlite_master DDL on modern
        # SQLite. Older engines need Alembic's copy/recreate compatibility path.
        modern = op.get_bind().dialect.server_version_info >= (3, 35, 0)
        with op.batch_alter_table("document_version", recreate="never" if modern else "always") as batch:
            batch.drop_column("embedding_model")
    op.drop_index("ix_retrieval_ticket_use_expires_at", table_name="retrieval_ticket_use")
    op.drop_table("retrieval_ticket_use")
