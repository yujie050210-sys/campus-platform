"""M2-B reversible schema and engine-specific drift admission."""
import sqlalchemy as sa
import pytest
from alembic import command
from app.core import migrations as M


def test_sqlite_roundtrip_and_pg_columns_forbidden(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm2b.sqlite'}")
    with engine.connect() as conn:
        cfg = M._build_config()
        M._attach(cfg, conn)
        with conn.begin():
            command.upgrade(cfg, "0010_m2a_rag_ingestion")
        assert len(sa.inspect(conn).get_table_names()) == 44
        conn.rollback()
        result = M.ensure_current(conn)
        assert result.revision == "0015_remove_community" and result.tables == 45
        assert M.ensure_current(conn).action == "unchanged"
        with conn.begin():
            command.downgrade(cfg, "0010_m2a_rag_ingestion")
        assert "retrieval_ticket_use" not in sa.inspect(conn).get_table_names()
        conn.rollback()
        assert M.ensure_current(conn).tables == 45
        with conn.begin():
            conn.exec_driver_sql("ALTER TABLE document_chunk ADD COLUMN search_tsv TEXT")
        with pytest.raises(M.SchemaMismatchError):
            M.ensure_current(conn)
    engine.dispose()
