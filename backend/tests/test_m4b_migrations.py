"""M4-B1 schema admission and migration failure atomicity, using synthetic SQLite."""
import sqlalchemy as sa
import pytest
from alembic import command
from alembic.script import ScriptDirectory
from types import SimpleNamespace
from sqlalchemy.dialects import postgresql, sqlite
from app.core import migrations as m

HEAD = '0014_m4b_community'


def test_empty_head_has_51_tables_and_new_constraints(tmp_path):
    engine = sa.create_engine('sqlite:///' + (tmp_path / 'new.db').as_posix())
    try:
        with engine.connect() as conn:
            cfg = m._build_config()
            m._attach(cfg, conn)
            with conn.begin():
                command.upgrade(cfg, m.REV_0014)
            assert len(sa.inspect(conn).get_table_names()) - 1 == 51
            inspector = sa.inspect(conn)
            assert {i['name'] for i in inspector.get_indexes('chat_message')} >= {'uq_chat_message_room_seq'}
            checks = {i['name']: i['sqltext'] for i in inspector.get_check_constraints('eval_candidate')}
            assert 'export_failed' in checks['ck_eval_candidate_status']
            assert {'hidden_at', 'retracted_at'} <= {i['name'] for i in inspector.get_columns('feed_share')}
    finally:
        engine.dispose()


@pytest.mark.parametrize('duplicate', [False, True])
def test_0013_upgrade_preflight_is_read_only_on_duplicate(tmp_path, duplicate):
    engine = sa.create_engine('sqlite:///' + (tmp_path / 'old.db').as_posix())
    try:
        with engine.begin() as conn:
            cfg = m._build_config()
            m._attach(cfg, conn)
            command.upgrade(cfg, m.REV_0013)
            conn.exec_driver_sql("INSERT INTO chat_room(id,name,description,is_open,last_seq,school_id,room_kind) VALUES(1,'orphan','',1,0,NULL,'campus')")
            if duplicate:
                conn.exec_driver_sql("INSERT INTO room_event(id,room_id,seq,event_type,created_at) VALUES(1,1,1,'synthetic',CURRENT_TIMESTAMP),(2,1,1,'synthetic',CURRENT_TIMESTAMP)")
        with engine.connect() as conn:
            if duplicate:
                with pytest.raises(Exception, match='(?i)preflight'):
                    m.ensure_current(conn)
                assert conn.scalar(sa.text('SELECT version_num FROM alembic_version')) == m.REV_0013
                assert conn.scalar(sa.text('SELECT room_kind FROM chat_room WHERE id=1')) == 'campus'
                assert 'feed_share' not in sa.inspect(conn).get_table_names()
            else:
                cfg = m._build_config()
                m._attach(cfg, conn)
                with conn.begin():
                    command.upgrade(cfg, m.REV_0014)
                assert len(sa.inspect(conn).get_table_names()) - 1 == 51
                assert conn.scalar(sa.text('SELECT room_kind FROM chat_room WHERE id=1')) == 'archived_orphan'
    finally:
        engine.dispose()


def test_inherited_eval_schema_and_utc_default_equivalence():
    from app.db.models import EvalCandidate
    table=EvalCandidate.__table__
    assert set(table.columns.keys()) == {
        'id','school_id','school_scope_id','source_type','source_ref','source_user_id','source_message_id',
        'source_feedback_id','dedup_key','normalized_question','question_redacted','bad_answer_redacted',
        'retrieval_meta_json','reason_code','issue_type','redaction_version','redaction_report_json','status',
        'expected_status','expected_reason_code','golden_answer','gold_evidence_keys_json','tags_json',
        'reject_reason','occurrence_count','sources_json','version','created_by','reviewed_by','reviewed_at',
        'export_started_at','exported_at','export_batch','export_sha256','export_error','created_at','updated_at'}
    assert m._normalize_server_default("(CURRENT_TIMESTAMP AT TIME ZONE 'UTC'::text)",dialect='postgresql') == m._normalize_server_default('CURRENT_TIMESTAMP')


def test_m4b_revision_head_fits_postgresql_version_column():
    """Alembic's default VARCHAR(32) must admit the actual script head."""
    heads = ScriptDirectory.from_config(m._build_config()).get_heads()
    assert heads == [m.REV_0015]
    assert m.HEAD_REVISION == m.REV_0015
    assert m.REV_0014 == HEAD
    assert all(len(revision) <= 32 for revision in heads)


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class _ReflectedFixture:
    """Handwritten inspector rows; no PostgreSQL connection or model metadata."""
    def __init__(self, table, dialect, *, predicate=None, columns=()):
        self.table = table
        self.predicate = predicate
        self.columns = list(columns)
        self.dialect = dialect
        self.bind = SimpleNamespace(
            dialect=postgresql.dialect() if dialect == 'postgresql' else sqlite.dialect(),
            execute=self._execute,
            exec_driver_sql=lambda sql: _Rows([]),
        )

    def _execute(self, statement, params=None):
        sql = str(statement)
        if self.predicate is None:
            return _Rows([])
        if self.dialect == 'postgresql':
            assert 'pg_indexes' in sql and params == {'t': self.table}
            return _Rows([('fixture_unique', f'CREATE UNIQUE INDEX fixture_unique ON public.{self.table} USING btree (id) WHERE {self.predicate}', False)])
        assert 'sqlite_master' in sql and params == {'t': self.table}
        return _Rows([(f'CREATE UNIQUE INDEX fixture_unique ON {self.table} (id) WHERE {self.predicate}',)])

    def get_table_names(self):
        return [self.table]

    def get_columns(self, table):
        assert table == self.table
        return self.columns

    def get_pk_constraint(self, table):
        return {'constrained_columns': []}

    def get_foreign_keys(self, table):
        return []

    def get_unique_constraints(self, table):
        return []

    def get_indexes(self, table):
        if self.predicate is None:
            return []
        return [{'name': 'fixture_unique', 'column_names': ['id'], 'unique': True,
                 'dialect_options': {self.dialect + '_where': sa.text(self.predicate)}}]


def _predicate_table(table, predicate, dialect):
    fixture = _ReflectedFixture(table, dialect, predicate=predicate)
    return m._reflect_business_schema(fixture).tables[table]


@pytest.mark.parametrize(('table', 'sqlite_where', 'pg_where'), [
    ('chat_room',
     "school_id IS NULL AND room_kind IN ('national','national_feed')",
     "(school_id IS NULL) AND (room_kind = ANY ((ARRAY['national'::character varying, 'national_feed'::character varying])::text[]))"),
    ('feed_share',
     'retracted_at IS NULL AND hidden_at IS NULL AND checkin_id IS NOT NULL',
     '((retracted_at IS NULL) AND (hidden_at IS NULL) AND (checkin_id IS NOT NULL))'),
])
def test_postgresql_reflected_partial_indexes_match_sqlite_contract(table, sqlite_where, pg_where):
    expected = _predicate_table(table, sqlite_where, 'sqlite')
    actual = _predicate_table(table, pg_where, 'postgresql')
    assert m._diff_table(expected, actual) == []


@pytest.mark.parametrize('pg_where', [
    "(school_id IS NULL) OR (room_kind = ANY ((ARRAY['national'::character varying, 'national_feed'::character varying])::text[]))",
    "(school_id IS NOT NULL) AND (room_kind = ANY ((ARRAY['national'::character varying, 'national_feed'::character varying])::text[]))",
    "(school_id IS NULL) AND (room_kind = ANY ((ARRAY['national'::character varying, 'campus_feed'::character varying])::text[]))",
    "(school_id IS NULL) AND (room_kind = ANY ((ARRAY['National'::character varying, 'national_feed'::character varying])::text[]))",
    "(school_id IS NULL) AND (room_kind <> ALL ((ARRAY['national'::character varying, 'national_feed'::character varying])::text[]))",
])
def test_postgresql_partial_index_rejects_changed_null_operator_member_or_literal(pg_where):
    expected = _predicate_table('chat_room', "school_id IS NULL AND room_kind IN ('national','national_feed')", 'sqlite')
    actual = _predicate_table('chat_room', pg_where, 'postgresql')
    assert m._diff_table(expected, actual), 'A changed predicate must remain schema drift'


@pytest.mark.parametrize(('sqlite_where', 'pg_where'), [
    ('retracted_at IS NULL AND hidden_at IS NULL AND checkin_id IS NOT NULL',
     '((retracted_at IS NULL) OR (hidden_at IS NULL) AND (checkin_id IS NOT NULL))'),
    ('(retracted_at IS NULL OR hidden_at IS NULL) AND checkin_id IS NOT NULL',
     '(retracted_at IS NULL) OR ((hidden_at IS NULL) AND (checkin_id IS NOT NULL))'),
    ("label = 'AND OR (national)' AND hidden_at IS NULL",
     "(label = 'OR AND (national)'::text) AND (hidden_at IS NULL)"),
    ("label = 'AND OR (national)' AND hidden_at IS NULL",
     "(label = 'AND OR national'::text) AND (hidden_at IS NULL)"),
    ("label = 'AND OR (national)' AND hidden_at IS NULL",
     "(label = 'AND OR (National)'::text) AND (hidden_at IS NULL)"),
    ("label = 'x'' AND OR (y)' AND hidden_at IS NULL",
     "(label = 'x'' OR AND (y)'::text) AND (hidden_at IS NULL)"),
])
def test_predicate_grouping_and_quoted_boolean_words_are_not_erased(sqlite_where, pg_where):
    assert m._diff_table(_predicate_table('feed_share', sqlite_where, 'sqlite'),
                         _predicate_table('feed_share', pg_where, 'postgresql'))


@pytest.mark.parametrize(('sqlite_where', 'pg_where'), [
    ("label = 'AND OR (national)' AND hidden_at IS NULL",
     "((label = 'AND OR (national)'::text) AND (hidden_at IS NULL))"),
    ("label = 'x'' AND OR (y)' AND hidden_at IS NULL",
     "((label = 'x'' AND OR (y)'::text) AND (hidden_at IS NULL))"),
    ("label = '(' AND hidden_at IS NULL",
     "((label = '('::text) AND (hidden_at IS NULL))"),
])
def test_predicate_parenthesis_normalization_respects_string_contents(sqlite_where, pg_where):
    assert m._diff_table(_predicate_table('feed_share', sqlite_where, 'sqlite'),
                         _predicate_table('feed_share', pg_where, 'postgresql')) == []


@pytest.mark.parametrize(('original', 'expected'), [
    ("(label = '(')", "label = '('"),
    ("(label = '(') AND hidden_at = ')'", "(label = '(') AND hidden_at = ')'"),
])
def test_outer_parenthesis_boundary_ignores_quoted_parenthesis(original, expected):
    assert m._strip_outer_parens(original) == expected


def _default_table(sql_type, default, dialect):
    fixture = _ReflectedFixture('synthetic_default', dialect, columns=[
        {'name': 'flag', 'type': sql_type, 'nullable': False, 'default': default},
    ])
    return m._table_from_inspector(fixture, 'synthetic_default')


@pytest.mark.parametrize(('pg_default', 'sqlite_default'), [('false', '0'), ('TRUE', '1'), ('(false)', '0'), ('(true)', '1')])
def test_reflected_boolean_defaults_accept_pg_literals_and_sqlite_numbers(pg_default, sqlite_default):
    assert m._diff_table(_default_table(sa.Boolean(), sqlite_default, 'sqlite'),
                         _default_table(sa.Boolean(), pg_default, 'postgresql')) == []


@pytest.mark.parametrize('sql_type', [sa.Integer(), sa.Text()], ids=['integer', 'text'])
@pytest.mark.parametrize(('pg_default', 'sqlite_default'), [('false', '0'), ('true', '1')])
def test_reflected_nonboolean_defaults_do_not_gain_boolean_equivalence(sql_type, pg_default, sqlite_default):
    assert m._diff_table(_default_table(sql_type, sqlite_default, 'sqlite'),
                         _default_table(sql_type, pg_default, 'postgresql'))


@pytest.mark.parametrize(('left', 'right'), [("'false'::text", "'False'"), ("'TRUE'::text", "'true'")])
def test_text_default_literal_case_is_significant(left, right):
    assert m._diff_table(_default_table(sa.Text(), right, 'sqlite'),
                         _default_table(sa.Text(), left, 'postgresql'))


@pytest.mark.parametrize(('pg_default', 'sqlite_default'), [('0', 'FALSE'), ('1', 'TRUE'), ('false', '0'), ('true', '1')])
def test_reflected_boolean_literals_are_symmetric_between_engines(pg_default, sqlite_default):
    assert m._diff_table(_default_table(sa.Boolean(), sqlite_default, 'sqlite'),
                         _default_table(sa.Boolean(), pg_default, 'postgresql')) == []


@pytest.mark.parametrize('dialect', ['sqlite', 'postgresql'])
@pytest.mark.parametrize(('boolean_literal', 'numeric_literal'), [('FALSE', '0'), ('TRUE', '1')])
def test_default_boolean_equivalence_requires_explicit_boolean_type(dialect, boolean_literal, numeric_literal):
    assert m._normalize_server_default(boolean_literal, dialect=dialect, is_boolean=True) == m._normalize_server_default(numeric_literal, dialect=dialect, is_boolean=True)
    assert m._normalize_server_default(boolean_literal, dialect=dialect, is_boolean=False) != m._normalize_server_default(numeric_literal, dialect=dialect, is_boolean=False)


@pytest.mark.parametrize(('pg_default', 'sqlite_default'), [
    ('true', '2'), ('true', '2.0'), ('false', '2'), ("'TRUE'::text", '1'), ("'false'::text", '0'),
    ('1 + 0', 'true'), ('2 - 1', 'true'), ('1::unknown_boolean', 'true'), ("'1'::character varying(1)", 'true'),
])
def test_boolean_normalization_does_not_evaluate_expressions_or_text_truthiness(pg_default, sqlite_default):
    assert m._diff_table(_default_table(sa.Boolean(), sqlite_default, 'sqlite'),
                         _default_table(sa.Boolean(), pg_default, 'postgresql'))


@pytest.mark.parametrize(('pg_default', 'sqlite_default'), [("'true'::text", '1'), ("'false'::text", '0')])
def test_quoted_text_boolean_words_are_not_numeric_defaults(pg_default, sqlite_default):
    assert m._diff_table(_default_table(sa.Text(), sqlite_default, 'sqlite'),
                         _default_table(sa.Text(), pg_default, 'postgresql'))


@pytest.mark.parametrize('pg_where', [
    "(school_id IS NULL) AND (room_kind = ANY ((ARRAY['national'::unknown_kind, 'national_feed'::unknown_kind])::text[]))",
    "(school_id IS NULL) AND (room_kind = ANY ((ARRAY['national'::character varying(8), 'national_feed'::character varying(8)])::text[]))",
    "(school_id IS NULL) AND (room_kind = ANY ((ARRAY['national'::character varying, 'national_feed'::character varying])::text[])) AND (1 + 1 = 2)",
])
def test_partial_predicate_unknown_length_casts_and_arithmetic_remain_drift(pg_where):
    expected = _predicate_table('chat_room', "school_id IS NULL AND room_kind IN ('national','national_feed')", 'sqlite')
    assert m._diff_table(expected, _predicate_table('chat_room', pg_where, 'postgresql'))


def test_predicate_cast_spelling_inside_string_is_preserved():
    expected = _predicate_table('feed_share', "label = 'x::text AND (y)' AND hidden_at IS NULL", 'sqlite')
    actual = _predicate_table('feed_share', "((label = 'x::text AND (y)'::text) AND (hidden_at IS NULL))", 'postgresql')
    erased_literal = _predicate_table('feed_share', "label = 'x AND (y)' AND hidden_at IS NULL", 'sqlite')
    assert m._diff_table(expected, actual) == []
    assert m._diff_table(erased_literal, actual)


def test_server_default_cast_spelling_inside_string_is_preserved():
    expected = _default_table(sa.Text(), "'payload::text'", 'sqlite')
    actual = _default_table(sa.Text(), "'payload::text'::text", 'postgresql')
    assert m._diff_table(expected, actual) == []
    assert m._diff_table(_default_table(sa.Text(), "'payload'", 'sqlite'), actual)


@pytest.mark.parametrize(('pg_default', 'sqlite_default'), [
    ('0.5::integer', '0.5'),
    ('1.6::bigint', '1.6'),
    ('1.239::numeric(3,2)', '1.239'),
    ('0.5::unknown_numeric', '0.5'),
])
def test_numeric_default_lossy_precision_or_unknown_cast_is_not_literal_equivalence(pg_default, sqlite_default):
    """A cast is an operation: fractional/precision changes must remain drift."""
    assert m._diff_table(_default_table(sa.Numeric(), sqlite_default, 'sqlite'),
                         _default_table(sa.Numeric(), pg_default, 'postgresql'))


@pytest.mark.parametrize(('pg_default', 'sqlite_default'), [('true::text', '1'), ('false::text', '0')])
def test_boolean_keyword_cast_to_text_is_not_a_boolean_default(pg_default, sqlite_default):
    assert m._diff_table(_default_table(sa.Boolean(), sqlite_default, 'sqlite'),
                         _default_table(sa.Boolean(), pg_default, 'postgresql'))


@pytest.mark.parametrize('pg_default', ["'0.0'::integer", "'1.6'::bigint"])
def test_quoted_fraction_cast_to_integer_is_not_the_original_literal(pg_default):
    sqlite_default = "'0.0'" if pg_default.startswith("'0.0'") else "'1.6'"
    assert m._diff_table(_default_table(sa.Numeric(), sqlite_default, 'sqlite'),
                         _default_table(sa.Numeric(), pg_default, 'postgresql'))


def test_unknown_cast_on_grouped_identifier_is_not_erased():
    expected = _predicate_table('feed_share', "label = 'assistant' AND hidden_at IS NULL", 'sqlite')
    actual = _predicate_table('feed_share', "(((label)::unknown_cast) = 'assistant'::text) AND (hidden_at IS NULL)", 'postgresql')
    assert m._diff_table(expected, actual)
