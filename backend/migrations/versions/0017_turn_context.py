"""0017: immutable per-turn context and message bindings."""
import re

import sqlalchemy as sa
from alembic import op

revision = "0017_turn_context"
down_revision = "0016_project"
branch_labels = depends_on = None


def checks(dialect):
    size = "octet_length(assembly_json)" if dialect == "postgresql" else "length(CAST(assembly_json AS BLOB))"
    return {
        "ck_turn_revision": "project_revision >= 1",
        "ck_turn_messages": "user_message_id <> assistant_message_id",
        "ck_turn_request_hash": "length(request_hash) = 64",
        "ck_turn_assembly_hash": "length(assembly_hash) = 64",
        "ck_turn_assembly_version": "assembly_version = 1",
        "ck_turn_assembly_size": f"{size} <= 262144",
    }


def upgrade():
    op.create_table(
        "conversation_turn",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("owner_id", sa.Integer, sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer, sa.ForeignKey("project.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("conversation_id", sa.Integer, sa.ForeignKey("conversation.id", ondelete="CASCADE"), nullable=False),
        sa.Column("client_request_id", sa.String(64), nullable=False),
        sa.Column("project_revision", sa.Integer, nullable=False),
        sa.Column("user_message_id", sa.Integer, sa.ForeignKey("message.id", ondelete="CASCADE"), nullable=False),
        sa.Column("assistant_message_id", sa.Integer, sa.ForeignKey("message.id", ondelete="CASCADE"), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("assembly_version", sa.Integer, nullable=False),
        sa.Column("assembly_json", sa.Text, nullable=False),
        sa.Column("assembly_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("owner_id", "client_request_id", name="uq_turn_owner_request"),
        sa.UniqueConstraint("user_message_id", name="uq_turn_user_message"),
        sa.UniqueConstraint("assistant_message_id", name="uq_turn_assistant_message"),
        *(sa.CheckConstraint(sql, name=name) for name, sql in checks(op.get_bind().dialect.name).items()),
    )
    op.create_index("ix_turn_conversation", "conversation_turn", ["conversation_id", "id"])
    op.create_index("ix_turn_project", "conversation_turn", ["project_id", "id"])


def downgrade():
    db = op.get_bind()
    for sql in (
        "SELECT 1 FROM conversation_turn LIMIT 1",
        "SELECT 1 FROM mutation_record WHERE action = 'conversation.turn' LIMIT 1",
        "SELECT 1 FROM conversation WHERE context_mode = 'per_turn' AND scope NOT IN ('campus','personal','study') LIMIT 1",
    ):
        if db.scalar(sa.text(sql)):
            raise RuntimeError("0017 数据阻止降级，请在独立路径恢复升级前备份")
    op.drop_table("conversation_turn")


def check_constraints(inspector):
    dialect = inspector.bind.dialect.name
    rows = inspector.get_check_constraints("conversation_turn")
    expected = checks(dialect)
    actual = {row["name"]: row["sqltext"] for row in rows}

    def normalize(sql):
        return re.sub(r'[\s()"]', "", sql.lower().replace("::text", ""))

    if len(rows) != len(expected) or actual.keys() != expected.keys() or any(
            normalize(actual[name]) != normalize(sql) for name, sql in expected.items()):
        return ["conversation_turn CHECK drift"]
    if dialect == "postgresql" and inspector.bind.scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'conversation_turn'::regclass "
        "AND contype = 'c' AND NOT convalidated)"
    )):
        return ["conversation_turn CHECK not validated"]
    return []
