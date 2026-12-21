"""Remove retired community data; retain private learning and owner binding."""
import json
import re
from decimal import Decimal
import sqlalchemy as sa
from alembic import op

revision = "0015_remove_community"
down_revision = "0014_m4b_community"
branch_labels = depends_on = None

REMOVED = ('feed_share', 'chat_report', 'room_event', 'chat_message', 'chat_restriction', 'chat_room')
OLD_KINDS = "kind IN ('ddl_due','class_soon','community_reply','campus_doc','system')"
NEW_KINDS = "kind IN ('ddl_due','class_soon','campus_doc','system')"


def _check_expression(sql):
    # Ignore only known reflection syntax outside SQL string literals.
    parts = re.split(r"('(?:''|[^'])*')", sql)
    for i in range(0, len(parts), 2):
        part = re.sub(r'::(?:character varying|text|boolean)(?:\[\])?(?![\w(])', '', parts[i], flags=re.I)
        parts[i] = re.sub(r'[\s()\[\]"]', '', part).lower()
    return ''.join(parts)


def check_constraints(inspector, current):
    problems = []
    notification_checks = inspector.get_check_constraints('user_notification')
    checks = {c['name']: c['sqltext'] for c in notification_checks}
    if set(checks) != {'ck_user_notification_kind'} or len(notification_checks) != 1:
        problems.append('user_notification CHECK set drift')
    kinds = NEW_KINDS if current else OLD_KINDS
    actual = _check_expression(checks.get('ck_user_notification_kind', ''))
    expected = _check_expression(kinds)
    any_expected = expected.replace('kindin', 'kind=anyarray', 1)
    if actual not in {expected, any_expected}:
        problems.append('user_notification.ck_user_notification_kind drift')
    checkin_checks = inspector.get_check_constraints('daily_checkin')
    checks = {c['name']: c['sqltext'] for c in checkin_checks}
    expected_checks = {'ck_daily_checkin_private'} if current else set()
    if set(checks) != expected_checks or len(checkin_checks) != len(expected_checks):
        problems.append('daily_checkin CHECK set drift')
    private = checks.get('ck_daily_checkin_private')
    if current and (private is None or _check_expression(private) not in {'share_note=false', 'share_note=0'}):
        problems.append('daily_checkin.ck_daily_checkin_private drift')
    if not current and private is not None:
        problems.append('unexpected daily_checkin.ck_daily_checkin_private')
    if inspector.bind.dialect.name == 'postgresql':
        rows = inspector.bind.execute(sa.text("SELECT conname FROM pg_constraint WHERE conname IN ('ck_user_notification_kind','ck_daily_checkin_private') AND NOT convalidated")).all()
        if rows:
            problems.append('community CHECK not validated')
    return problems


def _default_expression(value, column, table, dialect):
    if value is None:
        return None
    raw = str(value).strip()
    # Frozen integer PKs from 0001 use PostgreSQL SERIAL, not explicit defaults.
    if dialect == 'postgresql' and column.primary_key and isinstance(column.type, sa.Integer):
        sequence = re.fullmatch(r"nextval\('([^']+)'::regclass\)", raw, re.I)
        if sequence and sequence.group(1).replace('"', '') in {table + '_' + column.name + '_seq', 'public.' + table + '_' + column.name + '_seq'}:
            return None
    normalized = _check_expression(raw)
    if isinstance(column.type, (sa.Integer, sa.Numeric, sa.Float, sa.Boolean)):
        # Literal-only typed casts. No arithmetic, unknown casts or precision casts.
        if isinstance(column.type, sa.Integer):
            typed_integer = re.search(r'::(?:smallint|integer|bigint)$', normalized)
            if typed_integer:
                literal = normalized[:typed_integer.start()]
                unquoted = literal[1:-1] if literal.startswith("'") and literal.endswith("'") else literal
                if re.fullmatch(r'[+-]?\d+\.\d+', unquoted) and Decimal(unquoted) != Decimal(unquoted).to_integral_value():
                    return normalized
        normalized = re.sub(r'::(?:smallint|integer|bigint|numeric|real|doubleprecision|boolean)$', '', normalized)
        if isinstance(column.type, sa.Boolean):
            return {'false': '0', 'true': '1', "'false'": '0', "'true'": '1'}.get(normalized, normalized)
        literal = normalized[1:-1] if normalized.startswith("'") and normalized.endswith("'") else normalized
        if re.fullmatch(r'[+-]?\d+(?:\.\d+)?', literal):
            if '::' in raw and isinstance(column.type, sa.Integer) and Decimal(literal) != Decimal(literal).to_integral_value():
                return normalized
            return str(Decimal(literal).normalize())
    return normalized


def _preflight(conn):
    inspector = sa.inspect(conn)
    problems = check_constraints(inspector, False)
    expected = set(REMOVED)
    if not expected <= set(inspector.get_table_names()):
        problems.append('retired table missing before 0015')
    frozen = _frozen_tables()
    if inspector.get_view_names():
        problems.append('unexpected views before 0015')
    if conn.dialect.name == 'sqlite':
        triggers = conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='trigger'").all()
    else:
        triggers = conn.execute(sa.text('SELECT tgname FROM pg_trigger WHERE NOT tgisinternal')).all()
    if triggers:
        problems.append('unexpected triggers before 0015')
    for name in (*REMOVED, 'user_notification', 'daily_checkin'):
        if name not in inspector.get_table_names():
            continue
        table = frozen[name]
        columns = {c['name']: c for c in inspector.get_columns(name)}
        if set(columns) != set(table.c.keys()):
            problems.append(name + ' column set drift')
        for column in table.c:
            actual = columns.get(column.name)
            if actual is None:
                continue
            actual_type = ' '.join(actual['type'].compile(dialect=conn.dialect).upper().split())
            expected_type = ' '.join(column.type.compile(dialect=conn.dialect).upper().split())
            if (actual_type != expected_type
                    or actual['nullable'] != column.nullable
                    or getattr(actual['type'], 'length', None) != getattr(column.type, 'length', None)):
                problems.append(name + '.' + column.name + ' column drift')
            expected_default = str(column.server_default.arg) if column.server_default is not None and not isinstance(column.server_default, sa.Identity) else None
            actual_default = actual.get('default')
            if _default_expression(actual_default, column, name, conn.dialect.name) != _default_expression(expected_default, column, name, conn.dialect.name):
                problems.append(name + '.' + column.name + ' default drift')
        if tuple(inspector.get_pk_constraint(name)['constrained_columns']) != tuple(table.primary_key.columns.keys()):
            problems.append(name + ' primary key drift')
        expected_fks = {(tuple(fk.columns.keys()), tuple(e.target_fullname for e in fk.elements), (fk.ondelete or 'NO ACTION').upper())
                        for fk in table.foreign_key_constraints}
        if conn.dialect.name == 'sqlite':
            groups = {}
            for fk in conn.exec_driver_sql('PRAGMA foreign_key_list("' + name + '")').all():
                groups.setdefault(fk[0], []).append(fk)
            actual_fks = set()
            for group in groups.values():
                group.sort(key=lambda row: row[1])
                actual_fks.add((tuple(row[3] for row in group), tuple(row[2] + '.' + row[4] for row in group), group[0][6].upper()))
        else:
            actual_fks = {(tuple(fk['constrained_columns']), tuple(fk['referred_table'] + '.' + col for col in fk['referred_columns']),
                           (fk.get('options', {}).get('ondelete') or 'NO ACTION').upper()) for fk in inspector.get_foreign_keys(name)}
        if actual_fks != expected_fks:
            problems.append(name + ' foreign key drift')
        expected_checks = {check.name: _check_expression(str(check.sqltext)) for check in table.constraints if isinstance(check, sa.CheckConstraint)}
        actual_checks = inspector.get_check_constraints(name)
        if len(actual_checks) != len(expected_checks) or {check['name'] for check in actual_checks} != set(expected_checks):
            problems.append(name + ' CHECK set drift')
        for check in actual_checks:
            expected_check = expected_checks.get(check['name'])
            equivalent = {expected_check}
            if expected_check:
                equivalent.add(expected_check.replace('scopein', 'scope=anyarray').replace('kindin', 'kind=anyarray'))
            if _check_expression(check['sqltext']) not in equivalent:
                problems.append(name + ' CHECK expression drift')
        expected_uq = {tuple(c.columns.keys()) for c in table.constraints if isinstance(c, sa.UniqueConstraint)}
        actual_uq = {tuple(c['column_names']) for c in inspector.get_unique_constraints(name)}
        if expected_uq != actual_uq:
            problems.append(name + ' unique constraint drift')
        expected_indexes = {(i.name, tuple(i.columns.keys()), bool(i.unique)) for i in table.indexes}
        actual_indexes = {(i['name'], tuple(i['column_names']), bool(i['unique'])) for i in inspector.get_indexes(name)
                          if not i.get('duplicates_constraint')}
        if expected_indexes != actual_indexes:
            problems.append(name + ' index drift')
        for index in inspector.get_indexes(name):
            expected_index = next((i for i in table.indexes if i.name == index['name']), None)
            if expected_index is None:
                continue
            dialect = conn.dialect.name
            actual_where = index.get('dialect_options', {}).get(dialect + '_where')
            expected_where = expected_index.dialect_options[dialect].get('where')
            actual_text = _check_expression(str(actual_where)) if actual_where is not None else None
            expected_text = _check_expression(str(expected_where)) if expected_where is not None else None
            equivalent = {expected_text}
            if expected_text:
                equivalent.add(expected_text.replace('room_kindin', 'room_kind=anyarray'))
            if actual_text not in equivalent:
                problems.append(name + ' partial index predicate drift')
    for table in inspector.get_table_names():
        for fk in inspector.get_foreign_keys(table):
            if fk['referred_table'] in expected and table not in expected:
                problems.append('unknown inbound community foreign key')
    invalid = conn.scalar(sa.text("SELECT count(*) FROM user_notification WHERE kind NOT IN ('ddl_due','class_soon','community_reply','campus_doc','system')"))
    if invalid:
        problems.append('unexpected notification kind')
    if problems:
        raise RuntimeError('0015 preflight: ' + '; '.join(problems))


def _replace_checks(current):
    conn = op.get_bind()
    if conn.dialect.name == 'sqlite':
        tables = _frozen_tables()
        notification = tables['user_notification']
        checkin = tables['daily_checkin']
        if not current:
            for c in list(notification.constraints):
                if isinstance(c, sa.CheckConstraint):
                    notification.constraints.remove(c)
            notification.append_constraint(sa.CheckConstraint(NEW_KINDS, name='ck_user_notification_kind'))
            checkin.append_constraint(sa.CheckConstraint('share_note = false', name='ck_daily_checkin_private'))
        with op.batch_alter_table('user_notification', recreate='always', copy_from=notification) as batch:
            batch.drop_constraint('ck_user_notification_kind', type_='check')
            batch.create_check_constraint('ck_user_notification_kind', NEW_KINDS if current else OLD_KINDS)
        with op.batch_alter_table('daily_checkin', recreate='always', copy_from=checkin) as batch:
            if current:
                batch.create_check_constraint('ck_daily_checkin_private', 'share_note = false')
            else:
                batch.drop_constraint('ck_daily_checkin_private', type_='check')
    else:
        op.drop_constraint('ck_user_notification_kind', 'user_notification', type_='check')
        op.create_check_constraint('ck_user_notification_kind', 'user_notification', NEW_KINDS if current else OLD_KINDS)
        if current:
            op.create_check_constraint('ck_daily_checkin_private', 'daily_checkin', 'share_note = false')
        else:
            op.drop_constraint('ck_daily_checkin_private', 'daily_checkin', type_='check')


def upgrade():
    conn = op.get_bind()
    _preflight(conn)
    for name in REMOVED:
        op.drop_table(name)
    conn.execute(sa.text("DELETE FROM user_notification WHERE kind='community_reply'"))
    conn.execute(sa.text('UPDATE daily_checkin SET share_note=false WHERE share_note<>false'))
    for row in conn.execute(sa.text("SELECT user_id, action, key, result_json FROM mutation_record WHERE action='checkin.create'")):
        status = None
        try:
            result = json.loads(row.result_json)
            if not isinstance(result, dict) or not isinstance(result.get('checkin'), dict):
                raise ValueError('unknown receipt')
            result['checkin']['share_note'] = False
        except (ValueError, TypeError):
            result, status = {}, 'invalidated'
        conn.execute(sa.text('UPDATE mutation_record SET result_json=:result' + (', status=:status' if status else '') + ' WHERE user_id=:uid AND action=:action AND key=:key'), dict(result=json.dumps(result, ensure_ascii=False), status=status, uid=row.user_id, action=row.action, key=row.key))
    _replace_checks(True)
    op.add_column('user', sa.Column('workspace_id', sa.String(36), nullable=True))
    op.add_column('user', sa.Column('workspace_generation', sa.BigInteger, nullable=False, server_default='1'))
    op.add_column('user', sa.Column('workspace_is_demo', sa.Boolean, nullable=False, server_default=sa.false()))
    problems = check_constraints(sa.inspect(conn), True)
    if conn.dialect.name == 'sqlite' and conn.exec_driver_sql('PRAGMA foreign_key_check').all():
        problems.append('foreign key check failed')
    if problems:
        raise RuntimeError('0015 postflight: ' + '; '.join(problems))


def downgrade():
    _replace_checks(False)
    for name in ('workspace_is_demo', 'workspace_generation', 'workspace_id'):
        op.drop_column('user', name)
    tables = _frozen_tables()
    for name in reversed(REMOVED):
        if name == 'chat_room' and op.get_bind().dialect.name == 'sqlite':
            # 0009 appended this FK inline. Preserve that spelling so its frozen
            # native DROP COLUMN downgrade can still remove the column safely.
            op.execute("CREATE TABLE chat_room (id INTEGER NOT NULL PRIMARY KEY, name VARCHAR(80) NOT NULL, description VARCHAR(200) NOT NULL, is_open BOOLEAN NOT NULL, last_seq INTEGER NOT NULL, school_id INTEGER REFERENCES school(id) ON DELETE SET NULL, room_kind VARCHAR(24) DEFAULT 'campus' NOT NULL)")
            for index in tables[name].indexes:
                index.create(op.get_bind())
        else:
            tables[name].create(op.get_bind())

def _frozen_tables():
    """Frozen 0014 columns, named constraints and indexes (no ORM dependency)."""
    md = sa.MetaData()
    sa.Table('user', md, sa.Column('id', sa.Integer, primary_key=True))
    utc_default = sa.text("(CURRENT_TIMESTAMP AT TIME ZONE 'UTC')" if op.get_bind().dialect.name == "postgresql" else "CURRENT_TIMESTAMP")
    sa.Table('school', md, sa.Column('id', sa.Integer, primary_key=True))
    sa.Table('user_notification', md,
        sa.Column('id', sa.INTEGER(), sa.Identity(always=False), primary_key=True, nullable=False),
        sa.Column('user_id', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('kind', sa.VARCHAR(length=24), primary_key=False, nullable=False),
        sa.Column('dedup_key', sa.VARCHAR(length=128), primary_key=False, nullable=False),
        sa.Column('title', sa.VARCHAR(length=160), primary_key=False, nullable=False),
        sa.Column('body', sa.VARCHAR(length=500), primary_key=False, nullable=False, server_default=sa.text("''")),
        sa.Column('link_path', sa.VARCHAR(length=200), primary_key=False, nullable=False, server_default=sa.text("''")),
        sa.Column('meta_json', sa.TEXT(), primary_key=False, nullable=False, server_default=sa.text("'{}'")),
        sa.Column('is_read', sa.BOOLEAN(), primary_key=False, nullable=False, server_default=sa.text('0')),
        sa.Column('read_at', sa.DATETIME(), primary_key=False, nullable=True),
        sa.Column('created_at', sa.DATETIME(), primary_key=False, nullable=False, server_default=sa.text('CURRENT_TIMESTAMP')),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], name=None, ondelete='CASCADE'),
        sa.CheckConstraint("kind IN ('ddl_due','class_soon','community_reply','campus_doc','system')", name='ck_user_notification_kind'),
        sa.UniqueConstraint('user_id', 'dedup_key', name='uq_user_notification_dedup'),
    )
    sa.Index('ix_user_notification_user_id', md.tables['user_notification'].c['user_id'], unique=0)
    sa.Index('ix_user_notification_user_read_id', md.tables['user_notification'].c['user_id'], md.tables['user_notification'].c['is_read'], md.tables['user_notification'].c['id'], unique=0)
    sa.Table('daily_checkin', md,
        sa.Column('id', sa.INTEGER(), primary_key=True, nullable=False),
        sa.Column('user_id', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('local_date', sa.DATE(), primary_key=False, nullable=False),
        sa.Column('note', sa.TEXT(), primary_key=False, nullable=False),
        sa.Column('share_note', sa.BOOLEAN(), primary_key=False, nullable=False),
        sa.Column('created_at', sa.DATETIME(), primary_key=False, nullable=False),
        sa.Column('client_uuid', sa.VARCHAR(length=36), primary_key=False, nullable=True),
        sa.Column('deleted_at', sa.DATETIME(), primary_key=False, nullable=True),
        sa.Column('sync_seq', sa.BIGINT(), primary_key=False, nullable=False, server_default=sa.text("'0'")),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], name='fk_daily_checkin_user_id', ondelete='CASCADE'),
        sa.UniqueConstraint('user_id', 'local_date', name='uq_checkin_user_day'),
    )
    sa.Index('ix_daily_checkin_client_uuid', md.tables['daily_checkin'].c['client_uuid'], unique=0)
    sa.Index('ix_daily_checkin_local_date', md.tables['daily_checkin'].c['local_date'], unique=0)
    sa.Index('ix_daily_checkin_sync_seq', md.tables['daily_checkin'].c['sync_seq'], unique=0)
    sa.Index('ix_daily_checkin_user_id', md.tables['daily_checkin'].c['user_id'], unique=0)
    sa.Table('chat_room', md,
        sa.Column('id', sa.INTEGER(), primary_key=True, nullable=False),
        sa.Column('name', sa.VARCHAR(length=80), primary_key=False, nullable=False),
        sa.Column('description', sa.VARCHAR(length=200), primary_key=False, nullable=False),
        sa.Column('is_open', sa.BOOLEAN(), primary_key=False, nullable=False),
        sa.Column('last_seq', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('school_id', sa.INTEGER(), primary_key=False, nullable=True),
        sa.Column('room_kind', sa.VARCHAR(length=24), primary_key=False, nullable=False, server_default=sa.text("'campus'")),
        sa.ForeignKeyConstraint(['school_id'], ['school.id'], name='fk_chat_room_school_id', ondelete='SET NULL'),
    )
    sa.Index('ix_chat_room_school_id', md.tables['chat_room'].c['school_id'], unique=0)
    sa.Index('uq_chat_room_national_kind', md.tables['chat_room'].c['room_kind'], unique=1, sqlite_where=sa.text("school_id IS NULL AND room_kind IN ('national','national_feed')"), postgresql_where=sa.text("school_id IS NULL AND room_kind IN ('national','national_feed')"))
    sa.Index('uq_chat_room_school_kind', md.tables['chat_room'].c['school_id'], md.tables['chat_room'].c['room_kind'], unique=1, sqlite_where=sa.text('school_id IS NOT NULL'), postgresql_where=sa.text('school_id IS NOT NULL'))
    sa.Table('chat_restriction', md,
        sa.Column('id', sa.INTEGER(), primary_key=True, nullable=False),
        sa.Column('user_id', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('reason', sa.VARCHAR(length=300), primary_key=False, nullable=False),
        sa.Column('until', sa.DATETIME(), primary_key=False, nullable=True),
        sa.Column('created_by', sa.INTEGER(), primary_key=False, nullable=True),
        sa.Column('revoked_at', sa.DATETIME(), primary_key=False, nullable=True),
        sa.Column('created_at', sa.DATETIME(), primary_key=False, nullable=False),
        sa.ForeignKeyConstraint(['created_by'], ['user.id'], name='fk_chat_restriction_created_by', ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], name='fk_chat_restriction_user_id', ondelete='CASCADE'),
    )
    sa.Index('ix_chat_restriction_user_id', md.tables['chat_restriction'].c['user_id'], unique=0)
    sa.Table('chat_message', md,
        sa.Column('id', sa.INTEGER(), primary_key=True, nullable=False),
        sa.Column('room_id', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('sender_id', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('client_message_id', sa.VARCHAR(length=64), primary_key=False, nullable=False),
        sa.Column('content', sa.VARCHAR(length=2000), primary_key=False, nullable=False),
        sa.Column('reply_to_id', sa.INTEGER(), primary_key=False, nullable=True),
        sa.Column('room_seq', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('hidden', sa.BOOLEAN(), primary_key=False, nullable=False),
        sa.Column('hidden_reason', sa.VARCHAR(length=200), primary_key=False, nullable=False),
        sa.Column('created_at', sa.DATETIME(), primary_key=False, nullable=False),
        sa.ForeignKeyConstraint(['reply_to_id'], ['chat_message.id'], name='fk_chat_message_reply_to_id', ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['room_id'], ['chat_room.id'], name='fk_chat_message_room_id', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['sender_id'], ['user.id'], name='fk_chat_message_sender_id', ondelete='CASCADE'),
        sa.UniqueConstraint('sender_id', 'room_id', 'client_message_id', name='uq_chat_client_msg'),
    )
    sa.Index('ix_chat_message_room_id', md.tables['chat_message'].c['room_id'], unique=0)
    sa.Index('ix_chat_message_sender_id', md.tables['chat_message'].c['sender_id'], unique=0)
    sa.Index('uq_chat_message_room_seq', md.tables['chat_message'].c['room_id'], md.tables['chat_message'].c['room_seq'], unique=1)
    sa.Table('room_event', md,
        sa.Column('id', sa.INTEGER(), primary_key=True, nullable=False),
        sa.Column('room_id', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('seq', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('event_type', sa.VARCHAR(length=32), primary_key=False, nullable=False),
        sa.Column('message_id', sa.INTEGER(), primary_key=False, nullable=True),
        sa.Column('created_at', sa.DATETIME(), primary_key=False, nullable=False),
        sa.ForeignKeyConstraint(['message_id'], ['chat_message.id'], name='fk_room_event_message_id', ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['room_id'], ['chat_room.id'], name='fk_room_event_room_id', ondelete='CASCADE'),
    )
    sa.Index('ix_room_event_room_id', md.tables['room_event'].c['room_id'], unique=0)
    sa.Index('ix_room_event_seq', md.tables['room_event'].c['seq'], unique=0)
    sa.Index('uq_room_event_room_seq', md.tables['room_event'].c['room_id'], md.tables['room_event'].c['seq'], unique=1)
    sa.Table('chat_report', md,
        sa.Column('id', sa.INTEGER(), primary_key=True, nullable=False),
        sa.Column('message_id', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('reporter_id', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('reason', sa.VARCHAR(length=300), primary_key=False, nullable=False),
        sa.Column('status', sa.VARCHAR(length=16), primary_key=False, nullable=False),
        sa.Column('handler_id', sa.INTEGER(), primary_key=False, nullable=True),
        sa.Column('resolution', sa.VARCHAR(length=300), primary_key=False, nullable=False),
        sa.Column('created_at', sa.DATETIME(), primary_key=False, nullable=False),
        sa.ForeignKeyConstraint(['handler_id'], ['user.id'], name='fk_chat_report_handler_id', ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['message_id'], ['chat_message.id'], name='fk_chat_report_message_id', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['reporter_id'], ['user.id'], name='fk_chat_report_reporter_id', ondelete='CASCADE'),
    )
    sa.Index('ix_chat_report_message_id', md.tables['chat_report'].c['message_id'], unique=0)
    sa.Table('feed_share', md,
        sa.Column('id', sa.INTEGER(), sa.Identity(always=False), primary_key=True, nullable=False),
        sa.Column('message_id', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('checkin_id', sa.INTEGER(), primary_key=False, nullable=True),
        sa.Column('owner_id', sa.INTEGER(), primary_key=False, nullable=False),
        sa.Column('scope', sa.VARCHAR(length=16), primary_key=False, nullable=False),
        sa.Column('share_version', sa.INTEGER(), primary_key=False, nullable=False, server_default=sa.text("'1'")),
        sa.Column('anonymous', sa.BOOLEAN(), primary_key=False, nullable=False, server_default=sa.text('false')),
        sa.Column('retracted_at', sa.DATETIME(), primary_key=False, nullable=True),
        sa.Column('hidden_at', sa.DATETIME(), primary_key=False, nullable=True),
        sa.Column('created_at', sa.DATETIME(), primary_key=False, nullable=False, server_default=utc_default),
        sa.ForeignKeyConstraint(['owner_id'], ['user.id'], name=None, ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['checkin_id'], ['daily_checkin.id'], name=None, ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['message_id'], ['chat_message.id'], name=None, ondelete='CASCADE'),
        sa.CheckConstraint("scope IN ('campus','national')", name='ck_feed_share_scope'),
        sa.UniqueConstraint('message_id', name='uq_feed_share_message'),
        sa.UniqueConstraint('owner_id', 'checkin_id', 'scope', 'share_version', name='uq_feed_share_owner_checkin_ver'),
    )
    sa.Index('ix_feed_share_active_unique', md.tables['feed_share'].c['owner_id'], md.tables['feed_share'].c['checkin_id'], md.tables['feed_share'].c['scope'], unique=1, sqlite_where=sa.text('retracted_at IS NULL AND hidden_at IS NULL AND checkin_id IS NOT NULL'), postgresql_where=sa.text('retracted_at IS NULL AND hidden_at IS NULL AND checkin_id IS NOT NULL'))
    sa.Index('ix_feed_share_owner_active', md.tables['feed_share'].c['owner_id'], md.tables['feed_share'].c['retracted_at'], md.tables['feed_share'].c['hidden_at'], unique=0)
    return md.tables
