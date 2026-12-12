"""M4-B1 community and observability: 48 -> 51; static, fail-before-write DDL."""
import sqlalchemy as sa
from alembic import op

revision = "0014_m4b_community"
down_revision = "0013_m3d_personal_wiki"
branch_labels = None
depends_on = None


def _preflight(conn):
    # Inspect all conflicts before any DDL or data mutation, including SQLite.
    checks = [
        ("chat_message", "room_seq <= 0 OR room_seq IS NULL"),
        ("room_event", "seq <= 0 OR seq IS NULL"),
        ("chat_message", "(room_id, room_seq) IN (SELECT room_id, room_seq FROM chat_message GROUP BY room_id,room_seq HAVING COUNT(*)>1)"),
        ("room_event", "(room_id, seq) IN (SELECT room_id, seq FROM room_event GROUP BY room_id,seq HAVING COUNT(*)>1)"),
        ("chat_room", "school_id IS NOT NULL AND (school_id,room_kind) IN (SELECT school_id,room_kind FROM chat_room WHERE school_id IS NOT NULL GROUP BY school_id,room_kind HAVING COUNT(*)>1)"),
        ("chat_room", "school_id IS NULL AND room_kind IN ('national','national_feed') AND room_kind IN (SELECT room_kind FROM chat_room WHERE school_id IS NULL AND room_kind IN ('national','national_feed') GROUP BY room_kind HAVING COUNT(*)>1)"),
    ]
    for table, predicate in checks:
        ids = conn.execute(sa.text(f"SELECT id FROM {table} WHERE {predicate} ORDER BY id LIMIT 30")).scalars().all()
        if ids:
            raise RuntimeError(f"0014 preflight conflict {table}: primary keys {ids}")


def upgrade():
    conn = op.get_bind()
    _preflight(conn)
    utc_default = sa.text("(CURRENT_TIMESTAMP AT TIME ZONE 'UTC')" if conn.dialect.name == 'postgresql' else 'CURRENT_TIMESTAMP')
    demo = conn.execute(sa.text("SELECT id FROM chat_room WHERE school_id IS NULL AND room_kind='campus' AND name='学习交流室' AND description='重庆文理学院学生的学习讨论室（演示环境）' ORDER BY id")).scalars().all()
    school = conn.execute(sa.text('SELECT id FROM school WHERE id=3442')).scalar()
    occupied = conn.execute(sa.text("SELECT id FROM chat_room WHERE school_id=3442 AND room_kind='campus'")).scalar()
    if demo and school and not occupied:
        conn.execute(sa.text('UPDATE chat_room SET school_id=3442 WHERE id=:id'), {'id': demo[0]})
    conn.execute(sa.text("UPDATE chat_room SET room_kind='archived_orphan', is_open=false WHERE school_id IS NULL AND room_kind IN ('campus','campus_feed')"))
    for row in conn.execute(sa.text('SELECT id,last_seq FROM chat_room')).all():
        message_seq = conn.execute(sa.text('SELECT MAX(room_seq) FROM chat_message WHERE room_id=:id'), {'id': row.id}).scalar() or 0
        event_seq = conn.execute(sa.text('SELECT MAX(seq) FROM room_event WHERE room_id=:id'), {'id': row.id}).scalar() or 0
        conn.execute(sa.text('UPDATE chat_room SET last_seq=:seq WHERE id=:id'), {'seq': max(row.last_seq or 0, message_seq, event_seq), 'id': row.id})
    op.create_table('feed_share',
        sa.CheckConstraint("scope IN ('campus','national')", name='ck_feed_share_scope'),
        sa.UniqueConstraint('message_id', name='uq_feed_share_message'),
        sa.UniqueConstraint('owner_id', 'checkin_id', 'scope', 'share_version', name='uq_feed_share_owner_checkin_ver'),
        sa.Column('id', sa.Integer, sa.Identity(always=False), primary_key=True),
        sa.Column('message_id', sa.Integer, sa.ForeignKey('chat_message.id', ondelete='CASCADE'), nullable=False),
        sa.Column('checkin_id', sa.Integer, sa.ForeignKey('daily_checkin.id', ondelete='SET NULL'), nullable=True),
        sa.Column('owner_id', sa.Integer, sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('scope', sa.String(16), nullable=False),
        sa.Column('share_version', sa.Integer, nullable=False, server_default='1'),
        sa.Column('anonymous', sa.Boolean, nullable=False, server_default=sa.text('false')),
        sa.Column('retracted_at', sa.DateTime, nullable=True),
        sa.Column('hidden_at', sa.DateTime, nullable=True),
        sa.Column('created_at', sa.DateTime, nullable=False, server_default=utc_default)
    )
    op.create_index('ix_feed_share_active_unique', 'feed_share', ['owner_id', 'checkin_id', 'scope'], unique=True, sqlite_where=sa.text('retracted_at IS NULL AND hidden_at IS NULL AND checkin_id IS NOT NULL'), postgresql_where=sa.text('retracted_at IS NULL AND hidden_at IS NULL AND checkin_id IS NOT NULL'))
    op.create_index('ix_feed_share_owner_active', 'feed_share', ['owner_id', 'retracted_at', 'hidden_at'])
    op.create_table('citation_click_log',
        sa.UniqueConstraint('citation_id', 'user_id', name='uq_citation_click_cit_user'),
        sa.Column('id', sa.Integer, sa.Identity(always=False), primary_key=True),
        sa.Column('citation_id', sa.Integer, sa.ForeignKey('message_citation.id', ondelete='CASCADE'), nullable=False),
        sa.Column('answer_message_id', sa.Integer, sa.ForeignKey('message.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', sa.Integer, sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('clicked_at', sa.DateTime, nullable=False, server_default=utc_default)
    )
    op.create_index('ix_citation_click_msg_time', 'citation_click_log', ['answer_message_id', 'clicked_at'])
    op.create_index('ix_citation_click_user_time', 'citation_click_log', ['user_id', 'clicked_at'])
    op.create_table('eval_candidate',
        sa.CheckConstraint("status IN ('draft','needs_review','labelled','approved','exporting','export_failed','exported','rejected','retracted')", name='ck_eval_candidate_status'),
        sa.CheckConstraint("source_type IN ('feedback','knowledge_gap','manual')", name='ck_eval_candidate_source_type'),
        sa.CheckConstraint("expected_status IN ('','answered','refused','clarify')", name='ck_eval_candidate_expected_status'),
        sa.UniqueConstraint('school_scope_id', 'dedup_key', name='uq_eval_candidate_scope_dedup'),
        sa.Column('id', sa.Integer, sa.Identity(always=False), primary_key=True),
        sa.Column('school_id', sa.Integer, sa.ForeignKey('school.id', ondelete='SET NULL'), nullable=True),
        sa.Column('school_scope_id', sa.Integer, nullable=False, server_default='0'),
        sa.Column('source_type', sa.String(24), nullable=False),
        sa.Column('source_ref', sa.String(128), nullable=False, server_default=''),
        sa.Column('source_user_id', sa.Integer, sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('source_message_id', sa.Integer, sa.ForeignKey('message.id', ondelete='SET NULL'), nullable=True),
        sa.Column('source_feedback_id', sa.Integer, sa.ForeignKey('feedback.id', ondelete='SET NULL'), nullable=True),
        sa.Column('question_redacted', sa.Text, nullable=False),
        sa.Column('normalized_question', sa.String(512), nullable=False),
        sa.Column('bad_answer_redacted', sa.Text, nullable=False, server_default=''),
        sa.Column('retrieval_meta_json', sa.Text, nullable=False, server_default='{}'),
        sa.Column('reason_code', sa.String(48), nullable=False, server_default=''),
        sa.Column('issue_type', sa.String(24), nullable=False, server_default=''),
        sa.Column('status', sa.String(24), nullable=False, server_default='draft'),
        sa.Column('expected_status', sa.String(24), nullable=False, server_default=''),
        sa.Column('expected_reason_code', sa.String(48), nullable=False, server_default=''),
        sa.Column('golden_answer', sa.Text, nullable=False, server_default=''),
        sa.Column('gold_evidence_keys_json', sa.Text, nullable=False, server_default='[]'),
        sa.Column('tags_json', sa.Text, nullable=False, server_default='[]'),
        sa.Column('redaction_version', sa.String(16), nullable=False, server_default='v1'),
        sa.Column('redaction_report_json', sa.Text, nullable=False, server_default='{}'),
        sa.Column('dedup_key', sa.String(64), nullable=False),
        sa.Column('occurrence_count', sa.Integer, nullable=False, server_default='1'),
        sa.Column('sources_json', sa.Text, nullable=False, server_default='[]'),
        sa.Column('reject_reason', sa.String(300), nullable=False, server_default=''),
        sa.Column('version', sa.Integer, nullable=False, server_default='1'),
        sa.Column('created_by', sa.Integer, sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('reviewed_by', sa.Integer, sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
        sa.Column('reviewed_at', sa.DateTime, nullable=True),
        sa.Column('exported_at', sa.DateTime, nullable=True),
        sa.Column('export_batch', sa.String(64), nullable=True),
        sa.Column('export_sha256', sa.String(64), nullable=True),
        sa.Column('export_started_at', sa.DateTime, nullable=True),
        sa.Column('export_error', sa.String(300), nullable=False, server_default=''),
        sa.Column('created_at', sa.DateTime, nullable=False, server_default=utc_default),
        sa.Column('updated_at', sa.DateTime, nullable=False, server_default=utc_default)
    )
    op.create_index('ix_eval_candidate_status_created', 'eval_candidate', ['status', 'created_at'])
    op.create_index('ix_eval_candidate_school_status', 'eval_candidate', ['school_scope_id', 'status'])
    op.create_index('ix_eval_candidate_export_batch', 'eval_candidate', ['export_batch'])
    op.create_index('ix_eval_candidate_source_user_id', 'eval_candidate', ['source_user_id'])
    op.create_index('ix_eval_candidate_source_message_id', 'eval_candidate', ['source_message_id'])
    op.create_index('ix_eval_candidate_source_feedback_id', 'eval_candidate', ['source_feedback_id'])

    op.create_index('uq_chat_message_room_seq','chat_message',['room_id','room_seq'],unique=True)
    op.create_index('uq_room_event_room_seq','room_event',['room_id','seq'],unique=True)
    op.create_index('uq_chat_room_school_kind','chat_room',['school_id','room_kind'],unique=True,sqlite_where=sa.text('school_id IS NOT NULL'),postgresql_where=sa.text('school_id IS NOT NULL'))
    op.create_index('uq_chat_room_national_kind','chat_room',['room_kind'],unique=True,sqlite_where=sa.text("school_id IS NULL AND room_kind IN ('national','national_feed')"),postgresql_where=sa.text("school_id IS NULL AND room_kind IN ('national','national_feed')"))


def downgrade():
    for name, table in [('uq_chat_room_national_kind','chat_room'),('uq_chat_room_school_kind','chat_room'),('uq_room_event_room_seq','room_event'),('uq_chat_message_room_seq','chat_message')]:
        op.drop_index(name, table_name=table)
    op.drop_table('eval_candidate')
    op.drop_table('citation_click_log')
    op.drop_table('feed_share')
