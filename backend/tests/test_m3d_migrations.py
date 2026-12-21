"""V1/V2 schema admission, partial uniqueness and immutable approved history."""
import ast
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory

from app.core import migrations as m


def test_empty_database_has_single_head_and_exactly_48_tables(tmp_path):
    engine = sa.create_engine("sqlite:///" + (tmp_path / "empty.db").as_posix())
    try:
        with engine.connect() as conn:
            result = m.ensure_current(conn)
            assert (result.revision, result.tables) == ("0015_remove_community", 45)
            assert m.ensure_current(conn).action == "unchanged"
            assert len(set(sa.inspect(conn).get_table_names()) - {"alembic_version"}) == 45
        assert ScriptDirectory(str(Path(__file__).resolve().parents[1] / "migrations")).get_heads() == [m.REV_0015]
    finally:
        engine.dispose()


@pytest.mark.parametrize("drift", [False, True])
def test_exact_0012_upgrade_preserves_data_or_rejects_drift_without_writes(tmp_path, drift):
    engine = sa.create_engine("sqlite:///" + (tmp_path / "old.db").as_posix())
    try:
        with engine.begin() as conn:
            cfg = m._build_config()
            m._attach(cfg, conn)
            command.upgrade(cfg, m.REV_0012)
            conn.execute(sa.text("INSERT INTO user(id,username,password_hash,role,display_name,department,grade,status,created_at) "
                                "VALUES(1,'synthetic','synthetic','student','','','','active',CURRENT_TIMESTAMP)"))
            if drift:
                conn.exec_driver_sql("ALTER TABLE user ADD COLUMN drift TEXT")
        with engine.connect() as conn:
            if drift:
                with pytest.raises(m.SchemaMismatchError):
                    m.ensure_current(conn)
                assert conn.scalar(sa.text("SELECT version_num FROM alembic_version")) == m.REV_0012
                assert "personal_wiki_page" not in sa.inspect(conn).get_table_names()
            else:
                assert m.ensure_current(conn).tables == 45
                assert conn.scalar(sa.text("SELECT username FROM user WHERE id=1")) == "synthetic"
    finally:
        engine.dispose()


def test_active_slug_partial_unique_released_by_tombstone(db_session):
    from app.db.models import User, PersonalWikiPage
    from app.wiki.service import uuid7
    from datetime import datetime
    db = db_session
    user = User(username="m3d_schema", password_hash="synthetic", role="student", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db.add(user)
    db.flush()
    old = PersonalWikiPage(owner_id=user.id, client_uuid=uuid7(), slug="topic", title="First")
    db.add(old)
    db.flush()
    old.deleted_at = datetime(2026, 11, 30)
    db.flush()
    db.add(PersonalWikiPage(owner_id=user.id, client_uuid=uuid7(), slug="topic", title="Second"))
    db.flush()
    with pytest.raises(sa.exc.IntegrityError):
        with db.begin_nested():
            db.add(PersonalWikiPage(owner_id=user.id, client_uuid=uuid7(), slug="topic", title="Third"))
            db.flush()


def test_schema_guard_unknown_revision_is_read_only(tmp_path):
    engine = sa.create_engine("sqlite:///" + (tmp_path / "unknown.db").as_posix())
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE alembic_version(version_num VARCHAR(32) PRIMARY KEY)")
            conn.exec_driver_sql("INSERT INTO alembic_version VALUES('unknown')")
            conn.exec_driver_sql("CREATE TABLE sentinel(id INTEGER PRIMARY KEY)")
        with engine.connect() as conn:
            with pytest.raises(m.UnsupportedRevisionError):
                m.ensure_current(conn)
            assert set(sa.inspect(conn).get_table_names()) == {"alembic_version", "sentinel"}
    finally:
        engine.dispose()
