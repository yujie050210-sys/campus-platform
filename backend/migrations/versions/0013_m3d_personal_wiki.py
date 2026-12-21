"""M3-D personal Wiki: exactly three tables, no changes to approved revisions."""
import sqlalchemy as sa
from alembic import op

revision = "0013_m3d_personal_wiki"
down_revision = "0012_m3b_notifications"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('personal_wiki_page',
        sa.CheckConstraint("status IN ('fresh','stale','edited')", name='ck_personal_wiki_page_status'),
        sa.CheckConstraint("delete_reason IN ('','user_delete','doc_delete','privacy_purge')", name='ck_personal_wiki_page_delete_reason'),
        sa.UniqueConstraint('owner_id', 'client_uuid', name='uq_personal_wiki_page_owner_uuid'),
        sa.Column('id', sa.Integer, sa.Identity(always=False), primary_key=True),
        sa.Column('owner_id', sa.Integer, sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('client_uuid', sa.String(36), nullable=False),
        sa.Column('slug', sa.String(120), nullable=False),
        sa.Column('title', sa.String(160), nullable=False),
        sa.Column('category', sa.String(64), nullable=False, server_default='课程笔记'),
        sa.Column('body_md', sa.Text, nullable=False, server_default=''),
        sa.Column('backlinks_json', sa.Text, nullable=False, server_default='[]'),
        sa.Column('status', sa.String(16), nullable=False, server_default='fresh'),
        sa.Column('has_user_edits', sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column('compiled_candidate_md', sa.Text, nullable=True),
        sa.Column('compiled_candidate_meta_json', sa.Text, nullable=True),
        sa.Column('source_snapshot_hash', sa.String(64), nullable=False, server_default=''),
        sa.Column('version', sa.Integer, nullable=False, server_default='1'),
        sa.Column('sync_seq', sa.BigInteger, nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime, nullable=False, server_default=sa.text('CURRENT_TIMESTAMP')),
        sa.Column('updated_at', sa.DateTime, nullable=False, server_default=sa.text('CURRENT_TIMESTAMP')),
        sa.Column('deleted_at', sa.DateTime, nullable=True),
        sa.Column('delete_reason', sa.String(16), nullable=False, server_default='')
    )
    op.create_table('personal_wiki_source',
        sa.Column('wiki_page_id', sa.Integer, sa.ForeignKey('personal_wiki_page.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('document_id', sa.Integer, sa.ForeignKey('document.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('owner_id', sa.Integer, sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('version_id', sa.Integer, sa.ForeignKey('document_version.id', ondelete='CASCADE'), nullable=False),
        sa.Column('file_hash_snapshot', sa.String(64), nullable=False, server_default=''),
        sa.Column('parser_version_snapshot', sa.String(32), nullable=False, server_default=''),
        sa.Column('created_at', sa.DateTime, nullable=False, server_default=sa.text('CURRENT_TIMESTAMP'))
    )
    op.create_table('wiki_compile_task',
        sa.CheckConstraint("status IN ('queued','running','succeeded','failed','dead_letter','canceled')", name='ck_wiki_compile_task_status'),
        sa.CheckConstraint('attempt BETWEEN 0 AND 3 AND llm_calls_used BETWEEN 0 AND 3 AND repair_attempts BETWEEN 0 AND 1', name='ck_wiki_compile_task_budget'),
        sa.UniqueConstraint('owner_id', 'idempotency_key', name='uq_wiki_compile_task_owner_idem'),
        sa.Column('id', sa.Integer, sa.Identity(always=False), primary_key=True),
        sa.Column('owner_id', sa.Integer, sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('idempotency_key', sa.String(128), nullable=False),
        sa.Column('status', sa.String(16), nullable=False, server_default='queued'),
        sa.Column('stage', sa.String(24), nullable=False, server_default='queued'),
        sa.Column('progress', sa.Float, nullable=False, server_default='0'),
        sa.Column('attempt', sa.Integer, nullable=False, server_default='0'),
        sa.Column('llm_calls_used', sa.Integer, nullable=False, server_default='0'),
        sa.Column('repair_attempts', sa.Integer, nullable=False, server_default='0'),
        sa.Column('lease_token', sa.String(64), nullable=True),
        sa.Column('lease_expires_at', sa.DateTime, nullable=True),
        sa.Column('next_retry_at', sa.DateTime, nullable=True),
        sa.Column('source_snapshot_json', sa.Text, nullable=False),
        sa.Column('input_snapshot_hash', sa.String(64), nullable=False),
        sa.Column('options_json', sa.Text, nullable=False, server_default='{}'),
        sa.Column('provider_mode', sa.String(16), nullable=False, server_default='mock'),
        sa.Column('model_name', sa.String(120), nullable=False, server_default=''),
        sa.Column('prompt_version', sa.String(16), nullable=False, server_default='v1'),
        sa.Column('schema_version', sa.String(16), nullable=False, server_default='v1'),
        sa.Column('error_code', sa.String(64), nullable=True),
        sa.Column('error_summary', sa.String(300), nullable=True),
        sa.Column('result_summary_json', sa.Text, nullable=False, server_default='{}'),
        sa.Column('created_at', sa.DateTime, nullable=False, server_default=sa.text('CURRENT_TIMESTAMP')),
        sa.Column('started_at', sa.DateTime, nullable=True),
        sa.Column('finished_at', sa.DateTime, nullable=True),
        sa.Column('updated_at', sa.DateTime, nullable=False, server_default=sa.text('CURRENT_TIMESTAMP'))
    )
    op.create_index('ix_personal_wiki_page_owner_slug_active', 'personal_wiki_page', ['owner_id', 'slug'], unique=True, sqlite_where=sa.text('deleted_at IS NULL'), postgresql_where=sa.text('deleted_at IS NULL'))
    op.create_index('ix_personal_wiki_page_owner_sync', 'personal_wiki_page', ['owner_id', 'sync_seq', 'id'])
    op.create_index("ix_personal_wiki_page_owner_id", "personal_wiki_page", ["owner_id"])
    op.create_index('ix_personal_wiki_source_owner_doc', 'personal_wiki_source', ['owner_id', 'document_id'])
    op.create_index('ix_personal_wiki_source_version', 'personal_wiki_source', ['version_id'])
    op.create_index('ix_wiki_compile_task_owner_status', 'wiki_compile_task', ['owner_id', 'status', 'id'])
    op.create_index('ix_wiki_compile_task_reap', 'wiki_compile_task', ['status', 'lease_expires_at', 'next_retry_at', 'updated_at'])

def downgrade():
    op.drop_table("wiki_compile_task")
    op.drop_table("personal_wiki_source")
    op.drop_table("personal_wiki_page")
