"""B03-01 版本链与幂等存储验收（c1–c4）。

所有迁移库都是本测试 ``tmp_path`` 下的私有 SQLite 文件，独立 engine 在 ``finally``
dispose；幂等兼容用例走 B01 已接受底座（conftest 合成账号/进程私有库/mock 模型）。
旧基线 fixture 运行**真实冻结 0001 revision 的静态 DDL**生成旧结构，绝不用新
``metadata.create_all`` 冒充。不读真实库/.env/学校/网络/外部模型。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import textwrap
from contextlib import closing
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent
MIGRATIONS_DIR = BACKEND_DIR / "migrations"
BASELINE = "0001_baseline"
MID = "0002_transaction_foundation"
HEAD = "0015_remove_community"
BUSINESS_TABLES = 45
# 冻结历史 0001 的逐字节哈希（B03-01 不得回改）。
FROZEN_0001_SHA256 = "3d2edd94d5e0ed36048f1f3ad71e24a6ad21eb591bf4a8df9f81f5f2229b17dc"
API = "/api/v1"
BROWSER = "http://127.0.0.1:8000"
PASSWORD = "transaction-probe-password-2026"


# ---------------------------------------------------------------------------
# 私有库工具
# ---------------------------------------------------------------------------
@pytest.fixture
def private_engine(tmp_path: Path):
    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'private.db').as_posix()}", future=True)
    try:
        yield engine
    finally:
        engine.dispose()


def _engine(path: Path):
    return sa.create_engine(f"sqlite:///{path.as_posix()}", future=True)


def _frozen_0001_module():
    spec = importlib.util.spec_from_file_location(
        "_b03_frozen_0001", MIGRATIONS_DIR / "versions" / "0001_baseline.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_real_0001(db_path: Path) -> None:
    """运行真实冻结 0001 的静态 DDL 生成旧结构（无版本表），不冒充新 metadata。"""
    module = _frozen_0001_module()
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection)
            with connection.begin():
                with Operations.context(context):
                    module.upgrade()
    finally:
        engine.dispose()


def _seed_legacy(db_path: Path) -> None:
    """合成旧库行：User 关联行 + 带非空 result 的 MutationRecord（key 全表唯一）。"""
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute(
            "INSERT INTO user (id, username, password_hash, role, display_name, department, grade, "
            "status, created_at) VALUES (7, 'legacy_u', 'synthetic-hash', 'student', '旧库用户', "
            "'计算机', '2022', 'active', '2026-01-02 03:04:05')"
        )
        raw.execute(
            "INSERT INTO user (id, username, password_hash, role, display_name, department, grade, "
            "status, created_at) VALUES (8, 'legacy_v', 'synthetic-hash', 'student', '旧库用户二', "
            "'计算机', '2022', 'active', '2026-01-02 03:04:05')"
        )
        raw.execute(
            "INSERT INTO user_session (id, user_id, token_hash, csrf_token, created_at, expires_at, "
            "user_agent, ip_hint) VALUES (3, 7, 'tok-legacy', 'csrf-legacy', '2026-01-02 03:04:05', "
            "'2026-02-02 03:04:05', 'pytest-agent', '127.0.0.1')"
        )
        raw.execute(
            "INSERT INTO study_plan (id, owner_id, title, goal, start_date, end_date, daily_minutes, "
            "status, version, created_at, updated_at) VALUES (11, 7, '计划', '目标', '2026-01-01', "
            "'2026-03-01', 45, 'active', 4, '2026-01-02 03:04:05', '2026-01-03 00:00:00')"
        )
        raw.execute(
            "INSERT INTO mutation_record (key, user_id, action, request_hash, result_json, created_at) "
            "VALUES ('k7', 7, 'plan.create', 'hash-7', '{\"plan_id\": 11}', '2026-01-02 03:04:05')"
        )
        raw.execute(
            "INSERT INTO mutation_record (key, user_id, action, request_hash, result_json, created_at) "
            "VALUES ('k8', 8, 'task.create', 'hash-8', '{\"task_id\": 99}', '2026-01-02 03:04:06')"
        )
        raw.commit()


def _reflection(db_path: Path):
    from app.core import migrations as M

    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            return M._reflect_business_schema(sa.inspect(connection))
    finally:
        engine.dispose()


def _version(db_path: Path) -> list[tuple]:
    with closing(sqlite3.connect(db_path)) as raw:
        exists = raw.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version'"
        ).fetchone()
        if not exists:
            return []
        return raw.execute("SELECT version_num FROM alembic_version").fetchall()


def _snapshot(db_path: Path) -> list[tuple]:
    with closing(sqlite3.connect(db_path)) as raw:
        return sorted(
            raw.execute("SELECT type, name, tbl_name, sql FROM sqlite_master").fetchall(),
            key=lambda row: (row[0], row[1]),
        )


def _mutation_rows(db_path: Path) -> list[tuple]:
    with closing(sqlite3.connect(db_path)) as raw:
        return raw.execute(
            "SELECT key, user_id, action, request_hash, result_json, created_at FROM mutation_record "
            "ORDER BY user_id, action, key"
        ).fetchall()


def _alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return config


def _run_downgrade(db_path: Path) -> None:
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            config = _alembic_config()
            config.attributes["connection"] = connection
            with connection.begin():
                command.downgrade(config, BASELINE)
    finally:
        engine.dispose()


def _integrity(db_path: Path) -> None:
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []
        assert raw.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


# ---------------------------------------------------------------------------
# c1 版本链
# ---------------------------------------------------------------------------
def test_baseline_file_is_byte_frozen() -> None:
    digest = hashlib.sha256((MIGRATIONS_DIR / "versions" / "0001_baseline.py").read_bytes()).hexdigest()
    assert digest == FROZEN_0001_SHA256


def test_empty_database_reaches_head_created_then_unchanged(private_engine) -> None:
    from app.core import migrations as M
    from app.core.migrations import ensure_current

    db_path = Path(private_engine.url.database)
    with private_engine.connect() as connection:
        result = ensure_current(connection)
    assert result.action == "created"
    assert result.revision == HEAD
    assert result.tables == BUSINESS_TABLES
    assert _version(db_path) == [(HEAD,)]
    assert M._compare(M._head_schema(), _reflection(db_path)) == []
    _integrity(db_path)

    before = _snapshot(db_path)
    size = db_path.stat().st_size
    with private_engine.connect() as connection:
        again = ensure_current(connection)
    assert again.action == "unchanged"
    assert again.revision == HEAD
    assert _snapshot(db_path) == before
    assert db_path.stat().st_size == size


def test_versionless_exact_0001_adopted_then_upgraded_preserves_rows(tmp_path: Path) -> None:
    from app.core import migrations as M
    from app.core.migrations import ensure_current

    db_path = tmp_path / "legacy.db"
    _create_real_0001(db_path)
    _seed_legacy(db_path)
    rows_before = _mutation_rows(db_path)
    assert _version(db_path) == []
    # 旧结构确实等于冻结 0001（而非新 metadata）。
    assert M._compare(M._frozen_schema(), _reflection(db_path)) == []

    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            result = ensure_current(connection)
    finally:
        engine.dispose()

    assert result.action == "adopted"
    assert result.revision == HEAD
    assert result.tables == BUSINESS_TABLES
    assert _version(db_path) == [(HEAD,)]
    # 旧幂等结果逐字段保留（key/user_id/action/hash/result/created_at），新列取默认。
    assert _mutation_rows(db_path) == rows_before
    with closing(sqlite3.connect(db_path)) as raw:
        extras = raw.execute(
            "SELECT status, expires_at, resource_refs_json FROM mutation_record ORDER BY user_id, action"
        ).fetchall()
        assert extras == [("active", None, "[]"), ("active", None, "[]")]
        # User 关联行保留。
        assert raw.execute("SELECT COUNT(*) FROM user").fetchone() == (2,)
        assert raw.execute("SELECT user_id, token_hash FROM user_session").fetchone() == (7, "tok-legacy")
        assert raw.execute("SELECT owner_id, version FROM study_plan").fetchone() == (7, 4)
    assert M._compare(M._head_schema(), _reflection(db_path)) == []
    _integrity(db_path)


def test_known_0001_upgraded_preserves_rows(tmp_path: Path) -> None:
    from app.core.migrations import ensure_baseline, ensure_current

    db_path = tmp_path / "known.db"
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            assert ensure_baseline(connection).action == "created"
    finally:
        engine.dispose()
    _seed_legacy(db_path)
    rows_before = _mutation_rows(db_path)
    assert _version(db_path) == [(BASELINE,)]

    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            result = ensure_current(connection)
    finally:
        engine.dispose()
    assert result.action == "upgraded"
    assert result.revision == HEAD
    assert _mutation_rows(db_path) == rows_before
    assert _version(db_path) == [(HEAD,)]
    _integrity(db_path)


def test_composite_pk_allows_scoped_duplicates_and_rejects_exact(tmp_path: Path) -> None:
    from app.core.migrations import ensure_current

    db_path = tmp_path / "scoped.db"
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            ensure_current(connection)
    finally:
        engine.dispose()
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        for uid in (1, 2):
            raw.execute(
                "INSERT INTO user (id, username, password_hash, role, display_name, department, grade, "
                "status, created_at) VALUES (?, ?, 'h', 'student', 'U', 'd', 'g', 'active', "
                "'2026-01-01 00:00:00')",
                (uid, f"u{uid}"),
            )
        # 异用户同 key、异 action 同 key 均可插入。
        raw.execute("INSERT INTO mutation_record (key,user_id,action,request_hash,result_json,created_at) VALUES ('K',1,'a','h','{}','2026-01-01 00:00:00')")
        raw.execute("INSERT INTO mutation_record (key,user_id,action,request_hash,result_json,created_at) VALUES ('K',2,'a','h','{}','2026-01-01 00:00:00')")
        raw.execute("INSERT INTO mutation_record (key,user_id,action,request_hash,result_json,created_at) VALUES ('K',1,'b','h','{}','2026-01-01 00:00:00')")
        raw.commit()
        assert raw.execute("SELECT COUNT(*) FROM mutation_record").fetchone() == (3,)
        # 完全相同 (user_id, action, key) 仍唯一。
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute("INSERT INTO mutation_record (key,user_id,action,request_hash,result_json,created_at) VALUES ('K',1,'a','h','{}','2026-01-01 00:00:00')")
            raw.commit()
    pk_cols = sa.inspect(_engine(db_path)).get_pk_constraint("mutation_record")["constrained_columns"]
    assert pk_cols == ["user_id", "action", "key"]


def test_head_schema_equals_current_metadata(tmp_path: Path) -> None:
    from app.core import migrations as M
    from app.core.db import Base
    from app.db import models  # noqa: F401

    db_path = tmp_path / "metadata.db"
    engine = _engine(db_path)
    try:
        with engine.begin() as connection:
            Base.metadata.create_all(bind=connection)
    finally:
        engine.dispose()
    assert M._compare(M._head_schema(), _reflection(db_path)) == []


def test_baseline_schema_equals_frozen_old_schema(private_engine) -> None:
    from app.core import migrations as M
    from app.core.migrations import ensure_baseline

    with private_engine.connect() as connection:
        ensure_baseline(connection)
    db_path = Path(private_engine.url.database)
    assert M._compare(M._frozen_schema(), _reflection(db_path)) == []
    # 0001 不含 B03-01 新列（证明旧基线未被偷偷升级）。
    with closing(sqlite3.connect(db_path)) as raw:
        cols = {row[1] for row in raw.execute("PRAGMA table_info(mutation_record)")}
    assert cols == {"key", "user_id", "action", "request_hash", "result_json", "created_at"}


def test_0002_revision_is_static_ddl_without_runtime_metadata() -> None:
    import ast

    source = (MIGRATIONS_DIR / "versions" / "0002_transaction_foundation.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert imported == {"__future__", "alembic", "sqlalchemy"}, imported
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    # 不引用运行时业务 metadata / create_all / inspect / engine（get_bind 仅降级计数用）。
    assert not attributes & {"metadata", "create_all", "inspect", "engine"}, attributes


# ---------------------------------------------------------------------------
# c1 降级：无损还原 / 重复 key 显式拒绝
# ---------------------------------------------------------------------------
def test_downgrade_lossless_when_keys_unique(tmp_path: Path) -> None:
    from app.core.migrations import ensure_current

    db_path = tmp_path / "down_ok.db"
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            ensure_current(connection)
    finally:
        engine.dispose()
    _seed_legacy(db_path)  # key 全表唯一
    rows_before = _mutation_rows(db_path)
    _run_downgrade(db_path)
    assert _version(db_path) == [(BASELINE,)]
    assert _mutation_rows(db_path) == rows_before
    with closing(sqlite3.connect(db_path)) as raw:
        cols = {row[1] for row in raw.execute("PRAGMA table_info(mutation_record)")}
    assert cols == {"key", "user_id", "action", "request_hash", "result_json", "created_at"}
    _integrity(db_path)


def test_downgrade_refused_with_duplicate_keys_without_loss(tmp_path: Path) -> None:
    from app.core.migrations import ensure_current

    db_path = tmp_path / "down_dup.db"
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            ensure_current(connection)
    finally:
        engine.dispose()
    _seed_legacy(db_path)
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        # 复合主键下插入跨用户重复 key（升级后才可能）。
        raw.execute("INSERT INTO mutation_record (key,user_id,action,request_hash,result_json,created_at) VALUES ('k7',8,'plan.create','h','{}','2026-01-01 00:00:00')")
        raw.commit()
    before = _snapshot(db_path)
    rows_before = _mutation_rows(db_path)
    with pytest.raises(RuntimeError, match="重复 key"):
        _run_downgrade(db_path)
    # 拒绝后结构/行/版本完全不变（事务回滚）。
    assert _snapshot(db_path) == before
    assert _mutation_rows(db_path) == rows_before
    assert _version(db_path) == [(HEAD,)]
    _integrity(db_path)


# ---------------------------------------------------------------------------
# c2 严格拒绝与事务
# ---------------------------------------------------------------------------
def test_unknown_revision_refused_without_writes(tmp_path: Path) -> None:
    from app.core.migrations import UnsupportedRevisionError, ensure_current

    db_path = tmp_path / "unknown.db"
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            ensure_current(connection)
    finally:
        engine.dispose()
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("UPDATE alembic_version SET version_num='9999_future'")
        raw.commit()
    before = _snapshot(db_path)
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            with pytest.raises(UnsupportedRevisionError):
                ensure_current(connection)
    finally:
        engine.dispose()
    assert _snapshot(db_path) == before
    assert _version(db_path) == [("9999_future",)]


@pytest.mark.parametrize(
    "statement",
    [
        "DROP TABLE alembic_version; CREATE TABLE alembic_version (rev TEXT);",
        "INSERT INTO alembic_version (version_num) VALUES ('0003_future');",
        "DELETE FROM alembic_version;",
        "UPDATE alembic_version SET version_num='';",
    ],
)
def test_malformed_version_refused_without_writes(tmp_path: Path, statement: str) -> None:
    from app.core.migrations import UnsupportedRevisionError, ensure_current

    db_path = tmp_path / "malformed.db"
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            ensure_current(connection)
    finally:
        engine.dispose()
    with closing(sqlite3.connect(db_path)) as raw:
        raw.executescript(statement)
        raw.commit()
    before = _snapshot(db_path)
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            with pytest.raises(UnsupportedRevisionError):
                ensure_current(connection)
    finally:
        engine.dispose()
    assert _snapshot(db_path) == before


@pytest.mark.parametrize("version", [BASELINE, MID, HEAD])
def test_drift_under_known_version_refused_without_writes(tmp_path: Path, version: str) -> None:
    from app.core.migrations import SchemaMismatchError, ensure_baseline, ensure_current

    db_path = tmp_path / f"drift_{version}.db"
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            if version == BASELINE:
                ensure_baseline(connection)
            elif version == MID:
                config = _alembic_config()
                config.attributes["connection"] = connection
                with connection.begin():
                    command.upgrade(config, MID)
            else:
                ensure_current(connection)
    finally:
        engine.dispose()
    _seed_legacy(db_path)
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("ALTER TABLE user ADD COLUMN unexpected TEXT")
        raw.commit()
    before = _snapshot(db_path)
    rows_before = _mutation_rows(db_path)
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            with pytest.raises(SchemaMismatchError) as caught:
                ensure_current(connection)
    finally:
        engine.dispose()
    assert caught.value.differences
    assert _snapshot(db_path) == before
    assert _mutation_rows(db_path) == rows_before
    assert _version(db_path) == [(version,)]


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE VIEW user_view AS SELECT id, username FROM user;",
        "CREATE TRIGGER user_touch AFTER INSERT ON user BEGIN UPDATE user SET status='active' WHERE id=NEW.id; END;",
        "CREATE TABLE stash (id INTEGER PRIMARY KEY, payload TEXT);",
    ],
)
def test_extra_objects_under_head_refused_without_writes(tmp_path: Path, statement: str) -> None:
    from app.core.migrations import MigrationError, ensure_current

    db_path = tmp_path / "objects.db"
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            ensure_current(connection)
    finally:
        engine.dispose()
    with closing(sqlite3.connect(db_path)) as raw:
        raw.executescript(statement)
        raw.commit()
    before = _snapshot(db_path)
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            with pytest.raises(MigrationError):
                ensure_current(connection)
    finally:
        engine.dispose()
    assert _snapshot(db_path) == before


def test_versionless_current_schema_is_not_auto_stamped(tmp_path: Path) -> None:
    from app.core.db import Base
    from app.core.migrations import SchemaMismatchError, ensure_current
    from app.db import models  # noqa: F401

    db_path = tmp_path / "vhead.db"
    engine = _engine(db_path)
    try:
        with engine.begin() as connection:
            Base.metadata.create_all(bind=connection)  # 当前 head 结构，但无版本表
    finally:
        engine.dispose()
    before = _snapshot(db_path)
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            with pytest.raises(SchemaMismatchError) as caught:
                ensure_current(connection)
    finally:
        engine.dispose()
    assert "stamp" in str(caught.value)
    assert _snapshot(db_path) == before
    assert _version(db_path) == []


# 原 server default / partial index / expression index 负例在 ensure_current 下同样拒绝。
@pytest.mark.parametrize(
    "statement",
    [
        "DROP INDEX ix_study_task_owner_id; CREATE INDEX ix_study_task_owner_id ON study_task (owner_id) WHERE status = 'done';",
        "DROP INDEX ix_study_task_owner_id; CREATE INDEX ix_study_task_owner_id ON study_task (lower(owner_id));",
    ],
)
def test_index_semantic_drift_under_0001_refused(tmp_path: Path, statement: str) -> None:
    from app.core.migrations import SchemaMismatchError, ensure_current

    db_path = tmp_path / "index.db"
    _create_real_0001(db_path)
    _seed_legacy(db_path)
    with closing(sqlite3.connect(db_path)) as raw:
        raw.executescript(statement)
        raw.commit()
    before = _snapshot(db_path)
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            with pytest.raises(SchemaMismatchError) as caught:
                ensure_current(connection)
    finally:
        engine.dispose()
    assert any("索引" in item for item in caught.value.differences)
    assert _snapshot(db_path) == before
    assert _version(db_path) == []


def test_server_default_drift_under_0001_refused(tmp_path: Path) -> None:
    from app.core.migrations import SchemaMismatchError, ensure_current

    db_path = tmp_path / "default.db"
    _create_real_0001(db_path)
    _seed_legacy(db_path)
    # 12 步重建给 user.department 附加 server default（精确 0001 无默认）。
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("PRAGMA foreign_keys=OFF")
        original = raw.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='user'").fetchone()[0]
        line = next(l.strip() for l in original.splitlines() if l.strip().startswith("department "))
        rebuilt = original.replace(line, f"{line.rstrip(',')} DEFAULT 'x',")
        raw.execute(rebuilt.replace("CREATE TABLE user", 'CREATE TABLE "user__rb"', 1))
        raw.execute('INSERT INTO "user__rb" SELECT * FROM user')
        raw.execute("DROP TABLE user")
        raw.execute('ALTER TABLE "user__rb" RENAME TO user')
        raw.commit()
    before = _snapshot(db_path)
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            with pytest.raises(SchemaMismatchError) as caught:
                ensure_current(connection)
    finally:
        engine.dispose()
    assert any("默认值" in item for item in caught.value.differences)
    assert _snapshot(db_path) == before
    assert _version(db_path) == []


def test_active_caller_transaction_refused_and_rollback_valid(tmp_path: Path) -> None:
    from app.core.migrations import ActiveTransactionError, ensure_current

    db_path = tmp_path / "active.db"
    _create_real_0001(db_path)
    _seed_legacy(db_path)
    before = _snapshot(db_path)
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("UPDATE user SET display_name='caller-pending' WHERE id=7")
            assert connection.in_transaction()
            with pytest.raises(ActiveTransactionError):
                ensure_current(connection)
            assert connection.in_transaction()
            assert connection.exec_driver_sql("SELECT display_name FROM user WHERE id=7").scalar() == "caller-pending"
            connection.rollback()
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT display_name FROM user WHERE id=7").scalar() == "旧库用户"
    finally:
        engine.dispose()
    assert _snapshot(db_path) == before
    assert _version(db_path) == []


def test_non_sqlite_dialect_refused_before_any_sql() -> None:
    from app.core.migrations import UnsupportedDialectError, ensure_current

    class _Foreign:
        name = "mysql"

    class _Connection:
        dialect = _Foreign()

        def __getattr__(self, item):
            raise AssertionError(f"方言检查之前就访问了连接属性 {item}")

    with pytest.raises(UnsupportedDialectError):
        ensure_current(_Connection())  # type: ignore[arg-type]


def test_requires_explicit_connection_object() -> None:
    from app.core.migrations import ensure_current

    engine = sa.create_engine("sqlite://")
    try:
        with pytest.raises(TypeError):
            ensure_current(engine)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            ensure_current("sqlite://")  # type: ignore[arg-type]
    finally:
        engine.dispose()


def test_module_import_never_touches_default_engine_or_dotenv(tmp_path: Path) -> None:
    out = tmp_path / "import_probe.json"
    source = textwrap.dedent(
        """
        import json, os, sys, traceback
        from pathlib import Path
        out_path = Path(sys.argv[1]); backend = Path(sys.argv[2])
        attempts = []
        sys.path.insert(0, str(backend))
        def deny(*a, **k):
            attempts.append("create_engine"); raise SystemExit("forbidden engine during import")
        def deny_source(self, settings_cls, *a, **k):
            attempts.append("dotenv"); raise SystemExit("forbidden dotenv during import")
        import sqlalchemy, sqlalchemy.engine
        sqlalchemy.create_engine = deny
        sqlalchemy.engine.create.create_engine = deny
        from pydantic_settings.sources.providers.dotenv import DotEnvSettingsSource
        DotEnvSettingsSource.__init__ = deny_source
        DotEnvSettingsSource._read_env_files = deny
        payload = {"ok": False}
        try:
            import app.core.migrations as m
            payload["baseline"] = m.BASELINE_REVISION
            payload["head"] = m.HEAD_REVISION
            payload["core_db_loaded"] = "app.core.db" in sys.modules
            payload["config_loaded"] = "app.core.config" in sys.modules
            payload["ok"] = True
        except BaseException:
            payload["error"] = traceback.format_exc()
        payload["attempts"] = attempts
        out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        """
    )
    script = tmp_path / "import_probe.py"
    script.write_text(source, encoding="utf-8")
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    result = subprocess.run(
        [sys.executable, str(script), str(out), str(BACKEND_DIR)],
        cwd=str(PROJECT_DIR), capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120, env=env,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["ok"] is True, payload.get("error")
    assert payload["attempts"] == []
    assert payload["core_db_loaded"] is False
    assert payload["config_loaded"] is False
    assert payload["baseline"] == BASELINE
    assert payload["head"] == HEAD


# ---------------------------------------------------------------------------
# c3 启动恢复兼容（initialize_database 到 head + 备份含旧结果 + restore 可读）
# ---------------------------------------------------------------------------
def test_initialize_old_0001_to_head_backup_and_restore_read_old_results(tmp_path: Path) -> None:
    from app.core.database_lifecycle import initialize_database, restore_sqlite_backup
    from app.core.migrations import ensure_baseline

    db_path = tmp_path / "app.db"
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            ensure_baseline(connection)  # 已知 0001
    finally:
        engine.dispose()
    _seed_legacy(db_path)
    rows_before = _mutation_rows(db_path)

    engine = _engine(db_path)
    try:
        result = initialize_database(engine)
    finally:
        engine.dispose()
    assert result.action == "upgraded"
    assert result.revision == HEAD
    assert _mutation_rows(db_path) == rows_before  # 升级后旧结果仍在
    assert result.backup_path is not None
    backup = Path(result.backup_path)
    # 备份是迁移前一致副本： revision 仍是 0001，旧结果行完整。
    assert _version(backup) == [(BASELINE,)]
    assert _mutation_rows(backup) == rows_before

    restored = tmp_path / "restore" / "rehearsed.db"
    restore_sqlite_backup(backup, restored)
    assert _version(restored) == [(BASELINE,)]
    assert _mutation_rows(restored) == rows_before
    with closing(sqlite3.connect(restored)) as raw:
        assert raw.execute("SELECT result_json FROM mutation_record WHERE key='k7'").fetchone() == ('{"plan_id": 11}',)
    _integrity(restored)


def test_initialize_versionless_legacy_to_head_backup_has_no_version(tmp_path: Path) -> None:
    from app.core.database_lifecycle import initialize_database

    db_path = tmp_path / "legacy.db"
    _create_real_0001(db_path)
    _seed_legacy(db_path)
    rows_before = _mutation_rows(db_path)
    engine = _engine(db_path)
    try:
        result = initialize_database(engine)
    finally:
        engine.dispose()
    assert result.action == "adopted"
    assert result.revision == HEAD
    assert _mutation_rows(db_path) == rows_before
    backup = Path(result.backup_path)
    assert _version(backup) == []  # 备份在 stamp 之前
    assert _mutation_rows(backup) == rows_before


# ---------------------------------------------------------------------------
# c4 旧 replay/remember 与复合键兼容（最小查询调整，非完整并发）
# ---------------------------------------------------------------------------
def _make_user(db_session, username: str):
    from app.auth.service import hash_password
    from app.db.models import User

    user = User(
        username=username, password_hash=hash_password(PASSWORD), role="student",
        display_name=username, department="d", grade="g", status="active",
     school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    db_session.add(user)
    db_session.commit()
    return user


def test_replay_remember_roundtrip_and_hash_conflict_at_head(db_session) -> None:
    from app.core.errors import AppError
    from app.core.idempotency import remember, replay

    user = _make_user(db_session, "idem-roundtrip")
    payload = {"title": "计划"}
    result = {"plan_id": 1}
    assert replay(db_session, "key-1", user.id, "plan.create", payload) is None
    remember(db_session, "key-1", user.id, "plan.create", payload, result)
    db_session.commit()
    assert replay(db_session, "key-1", user.id, "plan.create", payload) == result
    with pytest.raises(AppError) as caught:
        replay(db_session, "key-1", user.id, "plan.create", {"title": "不同"})
    assert caught.value.code == "MUTATION_KEY_CONFLICT"
    assert caught.value.status_code == 409


def test_scoped_keys_are_independent_across_users_and_actions(db_session) -> None:
    from app.core.idempotency import remember, replay
    from app.db.models import MutationRecord
    from sqlalchemy import func, select

    alice = _make_user(db_session, "idem-alice")
    bob = _make_user(db_session, "idem-bob")
    remember(db_session, "shared", alice.id, "plan.create", {"a": 1}, {"r": "alice-plan"})
    remember(db_session, "shared", bob.id, "plan.create", {"a": 1}, {"r": "bob-plan"})
    remember(db_session, "shared", alice.id, "task.create", {"a": 1}, {"r": "alice-task"})
    db_session.commit()
    assert replay(db_session, "shared", alice.id, "plan.create", {"a": 1}) == {"r": "alice-plan"}
    assert replay(db_session, "shared", bob.id, "plan.create", {"a": 1}) == {"r": "bob-plan"}
    assert replay(db_session, "shared", alice.id, "task.create", {"a": 1}) == {"r": "alice-task"}
    count = db_session.scalar(select(func.count()).select_from(MutationRecord).where(MutationRecord.key == "shared"))
    assert count == 3


def test_remember_dedup_same_scope_and_new_column_defaults(db_session) -> None:
    from app.core.idempotency import remember
    from app.db.models import MutationRecord
    from sqlalchemy import func, select

    user = _make_user(db_session, "idem-dedup")
    remember(db_session, "dup", user.id, "plan.create", {"x": 1}, {"r": 1})
    db_session.commit()  # 首次落库（真实用法：去重发生在跨请求/跨提交之间）
    remember(db_session, "dup", user.id, "plan.create", {"x": 1}, {"r": 2})
    db_session.commit()
    count = db_session.scalar(select(func.count()).select_from(MutationRecord).where(MutationRecord.key == "dup"))
    assert count == 1
    record = db_session.get(MutationRecord, (user.id, "plan.create", "dup"))
    assert record.status == "active"
    assert record.expires_at is None
    assert record.resource_refs_json == "[]"
    assert json.loads(record.result_json) == {"r": 1}  # 首次结果不被覆盖


def test_http_plan_create_idempotent_replay_at_head(client, db_session) -> None:
    user = _make_user(db_session, "idem-http")
    login = __import__('tests.owner_support', fromlist=['launch_response']).launch_response(client, user.username)
    assert login.status_code == 200, login.text
    headers = {
        "Origin": BROWSER,
        "X-CSRF-Token": login.json()["csrf_token"],
        "X-Idempotency-Key": "http-key-1",
    }
    payload = {"title": "幂等计划", "daily_minutes": 60}
    first = client.post(f"{API}/plans", json=payload, headers=headers)
    assert first.status_code == 200, first.text
    second = client.post(f"{API}/plans", json=payload, headers=headers)
    assert second.status_code == 200, second.text
    assert first.json()["plan"]["id"] == second.json()["plan"]["id"]
    from app.db.models import MutationRecord
    from sqlalchemy import func, select

    count = db_session.scalar(
        select(func.count()).select_from(MutationRecord).where(MutationRecord.key == "http-key-1")
    )
    assert count == 1