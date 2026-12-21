"""0015: destructive DDL is confined to the six retired tables."""
import json

import pytest
import sqlalchemy as sa
from alembic import command

from app.core import migrations as m

REMOVED = {'feed_share', 'chat_report', 'room_event', 'chat_message', 'chat_restriction', 'chat_room'}
REVISION = '0015_remove_community'


def upgrade(conn, target):
    cfg = m._build_config()
    m._attach(cfg, conn)
    command.upgrade(cfg, target)


def test_new_database_has_private_head_and_45_tables(tmp_path):
    engine = sa.create_engine('sqlite:///' + (tmp_path / 'new.db').as_posix())
    try:
        with engine.connect() as conn:
            result = m.ensure_current(conn)
            assert (result.action, result.revision, result.tables) == ('created', REVISION, 45)
            assert m.ensure_current(conn).action == 'unchanged'
            inspector = sa.inspect(conn)
            assert not REMOVED & set(inspector.get_table_names())
            assert {'workspace_id', 'workspace_generation', 'workspace_is_demo'} <= {c['name'] for c in inspector.get_columns('user')}
            assert 'ck_daily_checkin_private' in {c['name'] for c in inspector.get_check_constraints('daily_checkin')}
    finally:
        engine.dispose()


def test_0014_roundtrip_restores_empty_tables_and_preserves_schema(tmp_path):
    engine = sa.create_engine('sqlite:///' + (tmp_path / 'roundtrip.db').as_posix())
    try:
        with engine.begin() as conn:
            upgrade(conn, m.REV_0014)
            before = m._reflect_business_schema(sa.inspect(conn))
        with engine.connect() as conn:
            assert m.ensure_current(conn).tables == 45
        with engine.begin() as conn:
            cfg = m._build_config()
            m._attach(cfg, conn)
            command.downgrade(cfg, m.REV_0014)
            assert m._compare(before, m._reflect_business_schema(sa.inspect(conn))) == []
            for table in REMOVED:
                assert conn.scalar(sa.text(f'SELECT count(*) FROM {table}')) == 0
        with engine.connect() as conn:
            assert m.ensure_current(conn).revision == REVISION
    finally:
        engine.dispose()


def test_checks_drift_is_rejected_before_writes(tmp_path):
    engine = sa.create_engine('sqlite:///' + (tmp_path / 'drift.db').as_posix())
    try:
        with engine.begin() as conn:
            upgrade(conn, m.REV_0014)
            from alembic.migration import MigrationContext
            from alembic.operations import Operations
            with Operations.context(MigrationContext.configure(conn)):
                from alembic import op
                with op.batch_alter_table('user_notification', recreate='always') as batch:
                    batch.drop_constraint('ck_user_notification_kind', type_='check')
                    batch.create_check_constraint('ck_user_notification_kind', "kind IN ('ddl_due','class_soon','community_reply','campus_doc','system') OR 1=1")
        with engine.connect() as conn:
            with pytest.raises(m.SchemaMismatchError):
                m.ensure_current(conn)
            assert conn.scalar(sa.text('SELECT version_num FROM alembic_version')) == m.REV_0014
            assert REMOVED <= set(sa.inspect(conn).get_table_names())
    finally:
        engine.dispose()


def test_populated_0014_preserves_private_rows_receipts_and_indexes(tmp_path):
    engine = sa.create_engine('sqlite:///' + (tmp_path / 'populated.db').as_posix())
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql('PRAGMA foreign_keys=ON')
            upgrade(conn, m.REV_0014)
            conn.execute(sa.text("INSERT INTO user(id,username,password_hash,role,display_name,department,grade,status,created_at) VALUES(7,'synthetic','!','student','S','','','active',CURRENT_TIMESTAMP)"))
            conn.execute(sa.text("INSERT INTO daily_checkin(id,user_id,local_date,note,share_note,created_at,client_uuid,sync_seq,deleted_at) VALUES(31,7,'2026-12-15','private',true,CURRENT_TIMESTAMP,'synthetic-checkin',22,CURRENT_TIMESTAMP)"))
            conn.execute(sa.text("INSERT INTO chat_room(id,name,description,is_open,last_seq,school_id,room_kind) VALUES(3,'S','S',true,1,3442,'campus')"))
            conn.execute(sa.text("INSERT INTO chat_message(id,room_id,sender_id,client_message_id,content,room_seq,hidden,hidden_reason,created_at) VALUES(9,3,7,'M','S',1,false,'',CURRENT_TIMESTAMP)"))
            conn.execute(sa.text('UPDATE chat_message SET reply_to_id=9 WHERE id=9'))
            conn.execute(sa.text("INSERT INTO feed_share(message_id,checkin_id,owner_id,scope) VALUES(9,31,7,'campus')"))
            for index, kind in enumerate(('ddl_due', 'class_soon', 'campus_doc', 'system', 'community_reply'), 80):
                conn.execute(sa.text("INSERT INTO user_notification(id,user_id,kind,dedup_key,title,body) VALUES(:id,7,:kind,:kind,'S','private')"), {'id': index, 'kind': kind})
            for key, result in [('known', {'checkin': {'share_note': True, 'note': 'private'}}), ('unknown', ['private'])]:
                conn.execute(sa.text("INSERT INTO mutation_record(user_id,action,key,request_hash,result_json,created_at) VALUES(7,'checkin.create',:key,'frozen',:result,CURRENT_TIMESTAMP)"), {'key': key, 'result': json.dumps(result)})
        with engine.connect() as conn:
            result = m.ensure_current(conn)
            assert result.tables == 45
            assert conn.execute(sa.text('SELECT id,note,share_note,client_uuid,sync_seq FROM daily_checkin')).one() == (31, 'private', 0, 'synthetic-checkin', 22)
            assert conn.execute(sa.text('SELECT id,kind,body FROM user_notification ORDER BY id')).all() == [(80, 'ddl_due', 'private'), (81, 'class_soon', 'private'), (82, 'campus_doc', 'private'), (83, 'system', 'private')]
            receipts = conn.execute(sa.text('SELECT key,result_json,status,request_hash FROM mutation_record ORDER BY key')).all()
            assert json.loads(receipts[0].result_json)['checkin']['share_note'] is False
            assert receipts[1].result_json == '{}' and receipts[1].status == 'invalidated'
            assert all(r.request_hash == 'frozen' for r in receipts)
            assert conn.exec_driver_sql('PRAGMA foreign_key_check').all() == []
            inspector = sa.inspect(conn)
            assert {i['name'] for i in inspector.get_indexes('daily_checkin')} == {'ix_daily_checkin_user_id', 'ix_daily_checkin_local_date', 'ix_daily_checkin_client_uuid', 'ix_daily_checkin_sync_seq'}
            assert {i['name'] for i in inspector.get_indexes('user_notification')} == {'ix_user_notification_user_id', 'ix_user_notification_user_read_id'}
            conn.rollback()
        with engine.begin() as conn:
            with pytest.raises(sa.exc.IntegrityError):
                with conn.begin_nested():
                    conn.execute(sa.text('UPDATE daily_checkin SET share_note=true'))
            with pytest.raises(sa.exc.IntegrityError):
                with conn.begin_nested():
                    conn.execute(sa.text("INSERT INTO user_notification(user_id,kind,dedup_key,title) VALUES(7,'community_reply','illegal','S')"))
            ident = conn.execute(sa.text("INSERT INTO user_notification(user_id,kind,dedup_key,title) VALUES(7,'system','next','S') RETURNING id")).scalar()
            assert ident > 83
    finally:
        engine.dispose()


@pytest.mark.parametrize('drift', ['trigger', 'foreign_key', 'predicate', 'extra_check'])
def test_direct_alembic_preflight_rejects_destructive_target_drift(tmp_path, drift):
    engine = sa.create_engine('sqlite:///' + (tmp_path / 'direct.db').as_posix())
    try:
        with engine.begin() as conn:
            upgrade(conn, m.REV_0014)
            if drift == 'trigger':
                conn.exec_driver_sql('CREATE TRIGGER synthetic AFTER UPDATE ON daily_checkin BEGIN SELECT 1; END')
            elif drift == 'predicate':
                conn.exec_driver_sql('DROP INDEX ix_feed_share_active_unique')
                conn.exec_driver_sql('CREATE UNIQUE INDEX ix_feed_share_active_unique ON feed_share(owner_id,checkin_id,scope) WHERE retracted_at IS NULL OR hidden_at IS NULL')
            elif drift == 'extra_check':
                from alembic.migration import MigrationContext
                from alembic.operations import Operations
                with Operations.context(MigrationContext.configure(conn)):
                    from alembic import op
                    with op.batch_alter_table('daily_checkin', recreate='always') as batch:
                        batch.create_check_constraint('unexpected_note_limit', 'length(note) < 100')
            else:
                from alembic.migration import MigrationContext
                from alembic.operations import Operations
                with Operations.context(MigrationContext.configure(conn)):
                    from alembic import op
                    with op.batch_alter_table('daily_checkin', recreate='always') as batch:
                        batch.drop_constraint('fk_daily_checkin_user_id', type_='foreignkey')
                        batch.create_foreign_key('fk_daily_checkin_user_id', 'user', ['user_id'], ['id'], ondelete='RESTRICT')
        with engine.begin() as conn:
            with pytest.raises(RuntimeError, match='preflight'):
                upgrade(conn, REVISION)
            assert conn.scalar(sa.text('SELECT version_num FROM alembic_version')) == m.REV_0014
            assert REMOVED <= set(sa.inspect(conn).get_table_names())
    finally:
        engine.dispose()


@pytest.mark.parametrize('actual', ["nextval('chat_room_id_seq'::regclass)", "nextval('public.chat_room_id_seq'::regclass)"])
def test_frozen_pg_serial_default_is_not_schema_drift(actual):
    from alembic.script import ScriptDirectory
    module = ScriptDirectory.from_config(m._build_config()).get_revision(REVISION).module
    column = sa.Column('id', sa.Integer, primary_key=True)
    assert module._default_expression(actual, column, 'chat_room', 'postgresql') is None
    assert module._default_expression("nextval('other_id_seq'::regclass)", column, 'chat_room', 'postgresql') is not None


def test_frozen_pg_typed_numeric_literals_preserve_meaning():
    from alembic.script import ScriptDirectory
    module = ScriptDirectory.from_config(m._build_config()).get_revision(REVISION).module
    column = sa.Column('share_version', sa.Integer)
    normalize = lambda value: module._default_expression(value, column, 'feed_share', 'postgresql')
    assert normalize("'1'") == normalize('1') == normalize('1::integer')
    assert normalize('1.6::integer') != normalize('1.6')
