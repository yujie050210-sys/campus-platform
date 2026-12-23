"""Add private projects and selection intents; preserve conversation identities."""
import re

import sqlalchemy as sa
from alembic import op

revision = "0016_project"
down_revision = "0015_remove_community"
branch_labels = depends_on = None

DEFAULT_VALUES = "is_default IN (false, true)"
CONTEXT_MODES = "context_mode IN ('legacy', 'per_turn')"
SOURCE_KINDS = "kind IN ('file', 'pack', 'session')"
SOURCE_MODES = "mode IN ('default', 'fixed')"
DEFAULT_PROJECT = sa.text("is_default = true")


def upgrade():
    op.create_table(
        "project",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("owner_id", sa.Integer, sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("description", sa.String(1000), nullable=False, server_default=""),
        sa.Column("is_default", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("revision", sa.Integer, nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.CheckConstraint(DEFAULT_VALUES, name="ck_project_is_default"),
    )
    op.create_index("ix_project_owner_id", "project", ["owner_id"])
    op.create_index(
        "uq_project_owner_default", "project", ["owner_id"], unique=True,
        sqlite_where=DEFAULT_PROJECT, postgresql_where=DEFAULT_PROJECT,
    )
    op.create_table(
        "project_source",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("project_id", sa.Integer, sa.ForeignKey("project.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("source_id", sa.String(64), nullable=False),
        sa.Column("version", sa.String(96), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False, server_default="default"),
        sa.CheckConstraint(SOURCE_KINDS, name="ck_project_source_kind"),
        sa.CheckConstraint(SOURCE_MODES, name="ck_project_source_mode"),
        sa.UniqueConstraint("project_id", "kind", "source_id", name="uq_project_source_target"),
    )
    # Inline ADD COLUMN avoids rebuilding conversation, which has cascading children.
    op.execute(
        "ALTER TABLE conversation ADD COLUMN project_id INTEGER "
        "CONSTRAINT fk_conversation_project_id REFERENCES project(id) ON DELETE SET NULL"
    )
    op.execute(
        "ALTER TABLE conversation ADD COLUMN context_mode VARCHAR(16) DEFAULT 'legacy' NOT NULL "
        f"CONSTRAINT ck_conversation_context_mode CHECK ({CONTEXT_MODES})"
    )
    op.create_index("ix_conversation_project_id", "conversation", ["project_id"])
    op.execute(sa.text(
        'INSERT INTO project (owner_id, name, is_default, created_at, updated_at) '
        'SELECT id, :name, true, created_at, created_at FROM "user" ORDER BY id'
    ).bindparams(name="默认项目"))
    op.execute(
        "UPDATE conversation SET project_id = (SELECT id FROM project "
        "WHERE owner_id = conversation.user_id AND is_default = true)"
    )


def downgrade():
    op.drop_index("ix_conversation_project_id", table_name="conversation")
    op.drop_column("conversation", "context_mode")
    op.drop_column("conversation", "project_id")
    op.drop_table("project_source")
    op.drop_table("project")


def _normalize_check(sql):
    # PostgreSQL reflects IN as = ANY (ARRAY[...]) and adds casts. Preserve
    # whitespace and casing inside literal values.
    parts = re.split(r"('(?:''|[^'])*')", sql)
    for index in range(0, len(parts), 2):
        part = re.sub(r"::(?:character varying|text|boolean)(?![\w(])", "", parts[index], flags=re.I)
        parts[index] = re.sub(r'[\s()\[\]"]', "", part).lower()
    return "".join(parts)


def check_constraints(inspector):
    """CHECKs supplement the normalized structural fingerprint."""
    problems = []
    for table, expected in (
        ("project", {"ck_project_is_default": DEFAULT_VALUES}),
        ("conversation", {"ck_conversation_context_mode": CONTEXT_MODES}),
        ("project_source", {"ck_project_source_kind": SOURCE_KINDS, "ck_project_source_mode": SOURCE_MODES}),
    ):
        rows = inspector.get_check_constraints(table)
        checks = {row["name"]: row["sqltext"] for row in rows}
        if checks.keys() != expected.keys() or len(rows) != len(expected):
            problems.append(f"{table} CHECK set drift")
            continue
        for name, expected_sql in expected.items():
            wanted = _normalize_check(expected_sql)
            reflected = _normalize_check(checks[name])
            any_form = _normalize_check(expected_sql.replace(" IN ", " = ANY ARRAY ", 1))
            if reflected not in (wanted, any_form):
                problems.append(f"{table}.{name} drift")
    if inspector.bind.dialect.name == "postgresql" and inspector.bind.scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM pg_constraint "
        "WHERE conrelid IN ('project'::regclass, 'conversation'::regclass, 'project_source'::regclass) "
        "AND contype = 'c' AND NOT convalidated)"
    )):
        problems.append("project CHECK not validated")
    return problems
