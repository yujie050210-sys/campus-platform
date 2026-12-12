"""M3-B persistent notifications; the preceding 44 business tables stay intact."""
import sqlalchemy as sa
from alembic import op

revision = "0012_m3b_notifications"
down_revision = "0011_m2b_hybrid_rag"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "user_notification",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("dedup_key", sa.String(128), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("body", sa.String(500), nullable=False, server_default=""),
        sa.Column("link_path", sa.String(200), nullable=False, server_default=""),
        sa.Column("meta_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("read_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.CheckConstraint("kind IN ('ddl_due','class_soon','community_reply','campus_doc','system')",
                           name="ck_user_notification_kind"),
        sa.UniqueConstraint("user_id", "dedup_key", name="uq_user_notification_dedup"),
    )
    op.create_index("ix_user_notification_user_id", "user_notification", ["user_id"])
    op.create_index("ix_user_notification_user_read_id", "user_notification", ["user_id", "is_read", "id"])


def downgrade():
    op.drop_index("ix_user_notification_user_read_id", table_name="user_notification")
    op.drop_index("ix_user_notification_user_id", table_name="user_notification")
    op.drop_table("user_notification")
