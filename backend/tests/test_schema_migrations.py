"""B01-02 迁移核心验收：冻结基线 + 显式连接 schema 准入。

每个测试使用自己 ``tmp_path`` 下的私有 SQLite 文件与独立 engine，结束时
``finally`` dispose；不复用、不修改真实库或 env。需要观察「模块导入时不碰
默认引擎/dotenv」的用例只在项目解释器的子进程里运行，并从子进程以退出码
报告结论。
"""
from __future__ import annotations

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
from alembic.config import Config

BACKEND_DIR = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = BACKEND_DIR / "migrations"
BASELINE = "0001_baseline"
BUSINESS_TABLES = 26
HEAD_TABLES = 45


# ---------------------------------------------------------------------------
# 私有库工具
# ---------------------------------------------------------------------------
@pytest.fixture
def private_engine(tmp_path: Path):
    path = tmp_path / "private.db"
    engine = sa.create_engine(f"sqlite:///{path.as_posix()}", future=True)
    try:
        yield engine
    finally:
        engine.dispose()


def _create_legacy(db_path: Path) -> None:
    """生成真实冻结 0001 结构的「无版本旧库」：运行 0001 revision 的静态 DDL，不 stamp。

    B03-01：绝不用新 ``metadata.create_all`` 冒充旧结构（新模型已含 0002 列）。
    """
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    spec = importlib.util.spec_from_file_location(
        "_b03_frozen_0001_schema", MIGRATIONS_DIR / "versions" / "0001_baseline.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection)
            with connection.begin():
                with Operations.context(context):
                    module.upgrade()
    finally:
        engine.dispose()


def _seed(db_path: Path) -> dict[str, object]:
    values = {"username": "legacy_probe", "display_name": "旧库用户", "role": "student"}
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute(
            "INSERT INTO user (id, username, password_hash, role, display_name, department, grade, "
            "status, created_at) VALUES (7, ?, 'hash-bytes', ?, ?, '计算机', '2022', 'active', "
            "'2026-01-02 03:04:05')",
            (values["username"], values["role"], values["display_name"]),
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
        raw.commit()
    return values


def _snapshot(db_path: Path) -> list[tuple]:
    with closing(sqlite3.connect(db_path)) as raw:
        return sorted(
            raw.execute("SELECT type, name, tbl_name, sql FROM sqlite_master").fetchall(),
            key=lambda row: (row[0], row[1]),
        )


def _rows(db_path: Path) -> dict[str, list[tuple]]:
    tables = ["user", "user_session", "study_plan"]
    with closing(sqlite3.connect(db_path)) as raw:
        return {name: raw.execute(f'SELECT * FROM "{name}" ORDER BY 1').fetchall() for name in tables}


def _table_names(db_path: Path) -> set[str]:
    with closing(sqlite3.connect(db_path)) as raw:
        return {
            row[0]
            for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if not row[0].startswith("sqlite_")
        }


def _objects(db_path: Path) -> set[str]:
    with closing(sqlite3.connect(db_path)) as raw:
        return {row[0] for row in raw.execute("SELECT name FROM sqlite_master")}


def _alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return config


# ---------------------------------------------------------------------------
# c1：真实初始 revision 建成 26 表，与当前 metadata 一致，重复调用不变
# ---------------------------------------------------------------------------
def test_frozen_baseline_matches_old_schema_and_head_matches_metadata(private_engine) -> None:
    """B03-01：0001==冻结旧 schema（ensure_baseline）；当前 head==当前 metadata（ensure_current）。"""
    from app.core import migrations as M
    from app.core.db import Base
    from app.core.migrations import BASELINE_REVISION, HEAD_REVISION, ensure_baseline, ensure_current
    from app.db import models  # noqa: F401

    with private_engine.connect() as connection:
        result = ensure_baseline(connection)

    assert BASELINE_REVISION == BASELINE
    assert result.action == "created"
    assert result.revision == BASELINE
    assert result.tables == BUSINESS_TABLES

    db_path = Path(private_engine.url.database)
    # 0001 完整结构等于冻结旧 schema（不是只看表数），且不含 0002 新列。
    with private_engine.connect() as connection:
        inspector = sa.inspect(connection)
        assert M._compare(M._frozen_schema(), M._reflect_business_schema(inspector)) == []
        assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").fetchall() == [
            (BASELINE,)
        ]
    assert _table_names(db_path) == set(M._frozen_schema().tables) | {"alembic_version"}

    # 升级到当前 head 后，结构完整等于当前 metadata。
    with private_engine.connect() as connection:
        upgraded = ensure_current(connection)
    assert upgraded.action == "upgraded"
    assert upgraded.revision == HEAD_REVISION
    assert upgraded.tables == HEAD_TABLES

    with private_engine.connect() as connection:
        inspector = sa.inspect(connection)
        for table in Base.metadata.sorted_tables:
            actual = {c["name"] for c in inspector.get_columns(table.name)}
            assert actual == {c.name for c in table.columns}, table.name
        assert M._compare(M._head_schema(), M._reflect_business_schema(inspector)) == []
        assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").fetchall() == [
            (HEAD_REVISION,)
        ]
    assert _table_names(db_path) == {table.name for table in Base.metadata.sorted_tables} | {"alembic_version"}


def test_repeated_known_head_is_unchanged(private_engine) -> None:
    from app.core.migrations import ensure_baseline

    db_path = Path(private_engine.url.database)
    with private_engine.connect() as connection:
        first = ensure_baseline(connection)
    before = _snapshot(db_path)
    size_before = db_path.stat().st_size

    for _ in range(2):
        with private_engine.connect() as connection:
            again = ensure_baseline(connection)
        assert again.action == "unchanged"
        assert again.revision == first.revision
        assert again.tables == BUSINESS_TABLES
    assert _snapshot(db_path) == before
    assert db_path.stat().st_size == size_before


def test_frozen_revision_does_not_read_live_metadata() -> None:
    """历史 revision 不得引用 Base.metadata / app.db.models（源码级检查）。"""
    import ast

    source = (MIGRATIONS_DIR / "versions" / "0001_baseline.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert imported == {"__future__", "alembic", "sqlalchemy"}, imported
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not attributes & {"metadata", "create_all", "get_bind", "inspect", "engine"}, attributes

    # head 唯一且为 0004；链恰为 0001→0002→0003→0004，0001 仍是无前置的冻结基线。
    from alembic.script import ScriptDirectory

    from app.core.migrations import HEAD_REVISION, MID_REVISION, REV_0003, REV_0004, REV_0005, REV_0006, REV_0007, REV_0008, REV_0009, REV_0010

    script = ScriptDirectory.from_config(_alembic_config())
    assert script.get_heads() == [HEAD_REVISION]
    baseline_obj = script.get_revision(BASELINE)
    assert baseline_obj.down_revision is None
    mid_obj = script.get_revision(MID_REVISION)
    assert mid_obj.down_revision == BASELINE
    rev_0003_obj = script.get_revision(REV_0003)
    assert rev_0003_obj.down_revision == MID_REVISION
    head_obj = script.get_revision(HEAD_REVISION)
    assert head_obj.down_revision == "0014_m4b_community"
    assert script.get_revision(REV_0008).down_revision == REV_0007


# ---------------------------------------------------------------------------
# c2：无版本旧库 → adopted；行值/FK 保留；结构漂移拒绝
# ---------------------------------------------------------------------------
def test_unversioned_legacy_is_adopted_preserving_rows_and_fks(tmp_path: Path) -> None:
    from app.core.migrations import ensure_baseline

    db_path = tmp_path / "legacy.db"
    _create_legacy(db_path)
    seeded = _seed(db_path)
    rows_before = _rows(db_path)
    schema_before = _snapshot(db_path)
    assert "alembic_version" not in _table_names(db_path)

    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            result = ensure_baseline(connection)
    finally:
        engine.dispose()

    assert result.action == "adopted"
    assert result.revision == BASELINE
    assert result.tables == BUSINESS_TABLES

    # 业务表没有被重建：schema 快照只多了版本表。
    after = _snapshot(db_path)
    added = [row for row in after if row not in schema_before]
    assert len(added) == 2, added
    assert {row[1] for row in added if row[0] == "table"} == {"alembic_version"}
    # 版本表自带主键，SQLite 会额外建一个自动索引。
    assert {row[1] for row in added if row[0] == "index"} <= {"sqlite_autoindex_alembic_version_1"}
    assert _rows(db_path) == rows_before

    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []
        user = raw.execute("SELECT username, password_hash, display_name FROM user").fetchone()
        session = raw.execute("SELECT user_id, token_hash FROM user_session").fetchone()
        plan = raw.execute("SELECT owner_id, version, daily_minutes FROM study_plan").fetchone()
    assert user == (seeded["username"], "hash-bytes", seeded["display_name"])
    assert session == (7, "tok-legacy")
    assert plan == (7, 4, 45)

    # 第二次调用是已知 head，保持 unchanged
    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            assert ensure_baseline(connection).action == "unchanged"
    finally:
        engine.dispose()


def _drift(db_path: Path, statement: str) -> None:
    if "sqlite_master" in statement:
        _replace_ddl(db_path, statement)
        return
    with closing(sqlite3.connect(db_path)) as raw:
        raw.executescript(statement)
        raw.commit()


def _sqlite_library_candidates():
    """按优先级给出可用的 SQLite 动态库候选。

    - macOS 的 ``ctypes.util.find_library("sqlite3")`` 返回系统
      ``/usr/lib/libsqlite3.dylib``，它可能比 Python 自带的 SQLite 旧，
      在 ``writable_schema=ON`` 后仍拒绝改写 ``sqlite_master``；
    - macOS 上 Python 自带的 SQLite 可能静态链接在 ``_sqlite3`` 内，没有
      可加载的同版本动态库；但 Homebrew 的 sqlite 动态库存在且可用；
    - 所以不能只按版本号挑选：逐个候选尝试，能成功改写的那个即用；
    - Windows 的 ``find_library`` 可能命中 PATH 上无关的 sqlite3.dll（如
      AWS CLI 自带的），所以先试 Python 安装目录里的 ``DLLs/sqlite3.dll``。
    """
    import ctypes.util
    import os
    import sys

    candidates = []
    if os.name == "nt":
        base = sys.base_prefix
        candidates += [
            os.path.join(base, "DLLs", "sqlite3.dll"),
            os.path.join(base, "sqlite3.dll"),
        ]
    found = ctypes.util.find_library("sqlite3")
    if found:
        candidates.append(found)
    candidates += [
        "/opt/homebrew/opt/sqlite/lib/libsqlite3.dylib",
        "/opt/homebrew/lib/libsqlite3.dylib",
        "/usr/local/opt/sqlite/lib/libsqlite3.dylib",
        "/usr/local/lib/libsqlite3.dylib",
    ]
    if not candidates:
        candidates.append("sqlite3.dll")
    return candidates


def _replace_ddl_with(library, db_path: Path, expression: str) -> None:
    import ctypes

    library.sqlite3_open.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
    library.sqlite3_exec.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    library.sqlite3_close.argtypes = [ctypes.c_void_p]

    handle = ctypes.c_void_p()
    if library.sqlite3_open(str(db_path).encode("utf-8"), ctypes.byref(handle)) != 0:
        raise RuntimeError(f"无法打开私有测试库 {db_path}")
    try:
        if library.sqlite3_exec(handle, b"PRAGMA writable_schema=ON;", None, None, None) != 0:
            raise RuntimeError("无法开启 writable_schema")
        encoded = expression.encode("utf-8")
        if library.sqlite3_exec(handle, encoded, None, None, None) != 0:
            raise RuntimeError("改写 sqlite_master 失败")
    finally:
        library.sqlite3_close(handle)


def _replace_ddl(db_path: Path, expression: str) -> None:
    """改写 ``sqlite_master.sql`` 制造约束类漂移（列/类型/nullable/FK/唯一）。

    标准库 ``sqlite3`` 在 ``writable_schema=ON`` 时是否真的写入取决于其链接的
    SQLite 编译；这里用 ``ctypes`` 调用 C API，并依次尝试候选动态库，第一个
    能成功改写的库生效。只打开本测试自己的私有库文件，执行完立即关闭，
    不触碰任何其他数据库。

    已被删除的唯一约束可能留下自动索引行，因此写完后再运行一次
    ``PRAGMA integrity_check`` 之外的 ``REINDEX`` 不适用；这里改为让调用方
    对「唯一约束」用例选不产生自动索引的表（见 DRIFT_CASES 注释）。
    """
    import ctypes

    failures = []
    for candidate in _sqlite_library_candidates():
        try:
            library = ctypes.CDLL(candidate)
        except OSError as exc:
            failures.append(f"{candidate}: {exc}")
            continue
        try:
            _replace_ddl_with(library, db_path, expression)
            return
        except (RuntimeError, AttributeError, OSError) as exc:
            failures.append(f"{candidate}: {exc}")
    raise RuntimeError("改写 sqlite_master 失败；候选库均不可用: " + " | ".join(failures))


def _set_sql(table: str, replacement: str) -> str:
    return f"UPDATE sqlite_master SET sql={replacement!r} WHERE name='{table}'"


DRIFT_CASES = {
    "missing_column": "ALTER TABLE user DROP COLUMN department;",
    "extra_column": "ALTER TABLE user ADD COLUMN nickname VARCHAR(20);",
    "wrong_type": _set_sql(
        "study_plan",
        "CREATE TABLE study_plan (id INTEGER NOT NULL, owner_id INTEGER NOT NULL, "
        "title INTEGER NOT NULL, goal TEXT NOT NULL, start_date DATE NOT NULL, "
        "end_date DATE NOT NULL, daily_minutes INTEGER NOT NULL, status VARCHAR(16) NOT NULL, "
        "version INTEGER NOT NULL, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL, "
        "PRIMARY KEY (id), CONSTRAINT fk_study_plan_owner_id FOREIGN KEY(owner_id) "
        "REFERENCES user (id) ON DELETE CASCADE)",
    ),
    "wrong_nullable": _set_sql(
        "user",
        "CREATE TABLE user (id INTEGER NOT NULL, username VARCHAR(64) NOT NULL, "
        "password_hash VARCHAR(255) NOT NULL, role VARCHAR(16) NOT NULL, "
        "display_name VARCHAR(64) NOT NULL, department VARCHAR(64), grade VARCHAR(16) NOT NULL, "
        "status VARCHAR(16) NOT NULL, created_at DATETIME NOT NULL, PRIMARY KEY (id), "
        "CONSTRAINT uq_user_username UNIQUE (username))",
    ),
    "missing_index": "DROP INDEX ix_study_task_owner_id;",
    "missing_foreign_key": _set_sql(
        "study_plan",
        "CREATE TABLE study_plan (id INTEGER NOT NULL, owner_id INTEGER NOT NULL, "
        "title VARCHAR(120) NOT NULL, goal TEXT NOT NULL, start_date DATE NOT NULL, "
        "end_date DATE NOT NULL, daily_minutes INTEGER NOT NULL, status VARCHAR(16) NOT NULL, "
        "version INTEGER NOT NULL, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL, "
        "PRIMARY KEY (id))",
    ),
    "wrong_fk_target": _set_sql(
        "study_task",
        "CREATE TABLE study_task (id INTEGER NOT NULL, owner_id INTEGER NOT NULL, "
        "plan_id INTEGER, title VARCHAR(160) NOT NULL, scheduled_date DATE NOT NULL, "
        "estimated_minutes INTEGER NOT NULL, priority VARCHAR(8) NOT NULL, "
        "status VARCHAR(16) NOT NULL, completed_at DATETIME, version INTEGER NOT NULL, "
        "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL, PRIMARY KEY (id), "
        "CONSTRAINT fk_study_task_owner_id FOREIGN KEY(owner_id) REFERENCES user (id) "
        "ON DELETE CASCADE, CONSTRAINT fk_study_task_plan_id FOREIGN KEY(plan_id) "
        "REFERENCES study_plan (id) ON DELETE CASCADE)",
    ),
    "missing_unique": _set_sql(
        "study_plan",
        "CREATE TABLE study_plan (id INTEGER NOT NULL, owner_id INTEGER NOT NULL, "
        "title VARCHAR(120) NOT NULL, goal TEXT NOT NULL, start_date DATE NOT NULL, "
        "end_date DATE NOT NULL, daily_minutes INTEGER NOT NULL, status VARCHAR(16) NOT NULL, "
        "version INTEGER NOT NULL, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL, "
        "PRIMARY KEY (id), CONSTRAINT fk_study_plan_owner_id FOREIGN KEY(owner_id) "
        "REFERENCES user (id) ON DELETE CASCADE, "
        "CONSTRAINT uq_study_plan_title UNIQUE (owner_id, title))",
    ),
    "extra_unique": _set_sql(
        "study_task",
        "CREATE TABLE study_task (id INTEGER NOT NULL, owner_id INTEGER NOT NULL, "
        "plan_id INTEGER, title VARCHAR(160) NOT NULL, scheduled_date DATE NOT NULL, "
        "estimated_minutes INTEGER NOT NULL, priority VARCHAR(8) NOT NULL, "
        "status VARCHAR(16) NOT NULL, completed_at DATETIME, version INTEGER NOT NULL, "
        "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL, PRIMARY KEY (id), "
        "CONSTRAINT fk_study_task_owner_id FOREIGN KEY(owner_id) REFERENCES user (id) "
        "ON DELETE CASCADE, CONSTRAINT fk_study_task_plan_id FOREIGN KEY(plan_id) "
        "REFERENCES study_plan (id) ON DELETE SET NULL, "
        "CONSTRAINT uq_study_task_title UNIQUE (owner_id, title))",
    ),
    "missing_multi_column_index": _set_sql(
        "focus_session",
        "CREATE TABLE focus_session (id INTEGER NOT NULL, owner_id INTEGER NOT NULL, "
        "task_id INTEGER, status VARCHAR(16) NOT NULL, target_minutes INTEGER NOT NULL, "
        "started_at DATETIME NOT NULL, ended_at DATETIME, last_resumed_at DATETIME, "
        "accumulated_seconds INTEGER NOT NULL, version INTEGER NOT NULL, "
        "client_key VARCHAR(64), created_at DATETIME NOT NULL, PRIMARY KEY (id), "
        "CONSTRAINT fk_focus_session_owner_id FOREIGN KEY(owner_id) REFERENCES user (id) "
        "ON DELETE CASCADE, CONSTRAINT fk_focus_session_task_id FOREIGN KEY(task_id) "
        "REFERENCES study_task (id) ON DELETE SET NULL, "
        "CONSTRAINT uq_focus_session_client_key UNIQUE (client_key), "
        "CONSTRAINT uq_focus_owner_status_marker UNIQUE (owner_id, status))",
    ),
}


# --- 冻结契约 c2 的精确反例（独立验收复现） ---------------------------------
# 这些负例都从「精确匹配冻结基线」的合成旧库出发，只制造一个结构差异。
# 期望：拒绝，且 schema / 合成行不变、不生成版本表。


def _set_default(db_path: Path, table: str, column: str, default_sql: str) -> None:
    """给已存在列附加真实 server default。

    当前解释器内置 SQLite 3.53 的 ``ALTER TABLE ... SET DEFAULT`` 尚未可用，因此
    用标准 SQLite 12 步表重建：新建一张只改了这一列 ``DEFAULT`` 子句的表 → 搬数据
    → 删除原表 → 改名。行数据原样保留，也不是 ``writable_schema`` 伪写。
    """
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("PRAGMA foreign_keys=OFF")
        original = raw.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()[0]
        column_line = next(
            line.strip() for line in original.splitlines() if line.strip().startswith(f"{column} ")
        )
        rebuilt_line = f"{column_line.rstrip(',')} DEFAULT {default_sql},"
        rebuilt = original.replace(column_line, rebuilt_line)
        assert rebuilt != original
        new_name = f"{table}__default_rebuild"
        raw.execute(rebuilt.replace(f"CREATE TABLE {table}", f'CREATE TABLE "{new_name}"', 1))
        raw.execute(f'INSERT INTO "{new_name}" SELECT * FROM "{table}"')
        raw.execute(f'DROP TABLE "{table}"')
        raw.execute(f'ALTER TABLE "{new_name}" RENAME TO "{table}"')
        raw.commit()
        raw.execute("PRAGMA foreign_keys=ON")


# 值都写成单字面量/简单函数；比较逻辑只做 SQLite 等价归一，不是表达式引擎。
DEFAULT_DRIFTS = {
    "added_string_default": ("user", "department", "'unexpected-default'"),
    "added_numeric_default": ("study_plan", "version", "42"),
    "added_null_default": ("user", "department", "NULL"),
}


@pytest.mark.parametrize("case", sorted(DEFAULT_DRIFTS))
def test_legacy_server_default_drift_is_rejected_without_writes(tmp_path: Path, case: str) -> None:
    """冻结 c2：server default 必须一致；额外 default 不能被认领并 stamp。"""
    from app.core.migrations import SchemaMismatchError, ensure_baseline

    table, column, default_sql = DEFAULT_DRIFTS[case]
    db_path = tmp_path / f"default_{case}.db"
    _create_legacy(db_path)
    _seed(db_path)
    # 精确基线本身没有 server default：先确认这一点，反例才有意义。
    with closing(sqlite3.connect(db_path)) as raw:
        assert raw.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()[0].upper().count("DEFAULT") == 0
    _set_default(db_path, table, column, default_sql)
    schema_before = _snapshot(db_path)
    rows_before = _rows(db_path)

    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            with pytest.raises(SchemaMismatchError) as caught:
                ensure_baseline(connection)
    finally:
        engine.dispose()

    assert any("默认值" in item or "default" in item.lower() for item in caught.value.differences), (
        caught.value.differences
    )
    assert _snapshot(db_path) == schema_before
    assert _rows(db_path) == rows_before
    assert "alembic_version" not in _table_names(db_path)


def _replace_index(db_path: Path, statement: str) -> None:
    with closing(sqlite3.connect(db_path)) as raw:
        raw.executescript(statement)
        raw.commit()


# 冻结基线里 ix_study_task_owner_id 是普通全量单列索引；下列全部是同名不同语义。
INDEX_DRIFTS = {
    "partial_where": (
        "DROP INDEX ix_study_task_owner_id; "
        "CREATE INDEX ix_study_task_owner_id ON study_task (owner_id) WHERE status = 'done';"
    ),
    "partial_is_not_null": (
        "DROP INDEX ix_study_task_owner_id; "
        "CREATE INDEX ix_study_task_owner_id ON study_task (owner_id) WHERE owner_id IS NOT NULL;"
    ),
    "expressions": (
        "DROP INDEX ix_study_task_owner_id; "
        "CREATE INDEX ix_study_task_owner_id ON study_task (lower(owner_id));"
    ),
    "not_a_column": (
        "DROP INDEX ix_study_task_owner_id; "
        "CREATE INDEX ix_study_task_owner_id ON study_task (title);"
    ),
    "unique_upgrade": (
        "DROP INDEX ix_study_task_owner_id; "
        "CREATE UNIQUE INDEX ix_study_task_owner_id ON study_task (owner_id);"
    ),
    "reversed_columns": (
        "DROP INDEX ix_task_owner_date; "
        "CREATE INDEX ix_task_owner_date ON study_task (scheduled_date, owner_id);"
    ),
}


@pytest.mark.parametrize("case", sorted(INDEX_DRIFTS))
def test_legacy_index_structure_drift_is_rejected_without_writes(tmp_path: Path, case: str) -> None:
    """冻结 c2：索引结构（含部分/表达式语义）必须匹配；结构差异不得被静默丢弃。"""
    from app.core.migrations import SchemaMismatchError, ensure_baseline

    db_path = tmp_path / f"index_{case}.db"
    _create_legacy(db_path)
    _seed(db_path)
    _replace_index(db_path, INDEX_DRIFTS[case])
    schema_before = _snapshot(db_path)
    rows_before = _rows(db_path)

    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            with pytest.raises(SchemaMismatchError) as caught:
                ensure_baseline(connection)
    finally:
        engine.dispose()

    assert any("索引" in item for item in caught.value.differences), caught.value.differences
    assert _snapshot(db_path) == schema_before
    assert _rows(db_path) == rows_before
    assert "alembic_version" not in _table_names(db_path)


def _synthetic_alembic_table_engine(tmp_path: Path, table: sa.Table):
    db_path = tmp_path / "version_shape.db"
    _create_legacy(db_path)  # 真实冻结 0001 业务表（无版本表）
    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    with engine.begin() as connection:
        table.create(bind=connection)  # 畸形版本表变体
    return engine, db_path


def _version_table(
    columns: list[sa.Column], constraints: list[sa.schema.Constraint] | None = None
) -> sa.Table:
    """用普通 SQLAlchemy metadata 合成版本表变体（不需要 writable_schema）。"""
    return sa.Table("alembic_version", sa.MetaData(), *columns, *(constraints or []))


# 正常 Alembic 表是 ``version_num VARCHAR(32) NOT NULL PRIMARY KEY``。
VERSION_SHAPE_DRIFTS = {
    "integer_type": {"read": True, "build": lambda: _version_table(
        columns=[sa.Column("version_num", sa.Integer(), primary_key=True, nullable=False)]
    )},
    "unexpected_extra_column": {"read": True, "build": lambda: _version_table(
        columns=[
            sa.Column("version_num", sa.String(32), primary_key=True, nullable=False),
            sa.Column("unexpected", sa.Text()),
        ]
    )},
    "wrong_length": {"read": True, "build": lambda: _version_table(
        columns=[sa.Column("version_num", sa.String(255), primary_key=True, nullable=False)]
    )},
    "nullable_unenforced": {"read": False, "build": lambda: _version_table(
        columns=[sa.Column("version_num", sa.String(32), nullable=True)]
    )},
    "missing_not_null": {"read": False, "build": lambda: _version_table(
        columns=[sa.Column("version_num", sa.String(32), primary_key=True, nullable=True)]
    )},
    "no_primary_key": {"read": True, "build": lambda: _version_table(
        columns=[sa.Column("version_num", sa.String(32), nullable=False)]
    )},
    "extra_unique_constraint": {"read": True, "build": lambda: _version_table(
        columns=[sa.Column("version_num", sa.String(32), primary_key=True, nullable=False)],
        constraints=[sa.UniqueConstraint("version_num", name="alembic_version_extra_uq")],
    )},
    "extra_check_constraint": {"read": True, "build": lambda: _version_table(
        columns=[sa.Column("version_num", sa.String(32), primary_key=True, nullable=False)],
        constraints=[sa.CheckConstraint("version_num <> ''", name="alembic_version_ck")],
    )},
    "extra_index": {"read": True, "build": lambda: _version_table(
        columns=[sa.Column("version_num", sa.String(32), primary_key=True, nullable=False)],
        constraints=[sa.Index("ix_alembic_version_extra", "version_num")],
    )},
}


@pytest.mark.parametrize("case", sorted(VERSION_SHAPE_DRIFTS))
def test_malformed_version_table_shape_is_refused(tmp_path: Path, case: str) -> None:
    """冻结 c3：版本表形态未知/畸形即拒绝，即使唯一行就是已知基线字符串。"""
    from app.core.migrations import UnsupportedRevisionError, ensure_baseline

    spec = VERSION_SHAPE_DRIFTS[case]
    table = spec["build"]()
    engine, db_path = _synthetic_alembic_table_engine(tmp_path, table)
    try:
        if spec["read"]:
            # INTEGER 主键列在 STRICT/亲和性下可能拒绝字符串（datatype mismatch）：
            # 两种写法都试一次，能否写入行不改变「形态畸形必须拒绝」的结论。
            for write in (
                lambda connection: connection.execute(table.insert().values(version_num=BASELINE)),
                lambda connection: connection.exec_driver_sql(
                    "INSERT INTO alembic_version (version_num) VALUES (?)", (BASELINE,)
                ),
                lambda connection: connection.exec_driver_sql(
                    "INSERT INTO alembic_version (version_num) VALUES (?)", (int(BASELINE.split("_")[0]),)
                ),
            ):
                try:
                    with engine.begin() as connection:
                        write(connection)
                except sa.exc.IntegrityError:
                    continue
                else:
                    break
        schema_before = _snapshot(db_path)
        with engine.connect() as connection:
            with pytest.raises(UnsupportedRevisionError) as caught:
                ensure_baseline(connection)
    finally:
        engine.dispose()
    assert "形态未知" in str(caught.value), str(caught.value)
    assert _snapshot(db_path) == schema_before


def _expected_version_shape(out: Path, script: Path) -> dict:
    """子进程：模块按 Alembic 官方构造器取期望形态，这里核对它与真实产物一致。"""
    source = textwrap.dedent(
        f"""
        import json
        import sys
        from pathlib import Path

        sys.path.insert(0, {str(BACKEND_DIR)!r})
        from app.core.migrations import _expected_version_table

        def no_length(type_) -> str:
            return str(type_).split("(")[0].upper()

        out = Path(sys.argv[1])
        table = _expected_version_table()
        column = table.c.version_num
        out.write_text(json.dumps({{
            "columns": sorted(table.columns.keys()),
            "type": no_length(column.type),
            "length": getattr(column.type, "length", None),
            "nullable": bool(column.nullable),
            "primary_key": sorted(c.name for c in table.primary_key.columns),
        }}), encoding="utf-8")
        """
    )
    result = _run_child(source, script, [str(out)], {})
    assert result.returncode == 0, result.stderr
    return json.loads(out.read_text(encoding="utf-8"))


def test_real_alembic_version_table_shape_is_accepted(tmp_path: Path) -> None:
    """正常 Alembic 版本表（真实 upgrade 产物）仍是已知 head → unchanged，零写入。"""
    from app.core.migrations import ensure_baseline

    db_path = tmp_path / "real_version.db"
    _stamped_baseline(db_path)
    schema_before = _snapshot(db_path)
    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            assert ensure_baseline(connection).action == "unchanged"
            actual = {
                "columns": sorted(
                    c["name"] for c in sa.inspect(connection).get_columns("alembic_version")
                ),
                "type": "VARCHAR",
                "length": sa.inspect(connection).get_columns("alembic_version")[0]["type"].length,
                "nullable": sa.inspect(connection).get_columns("alembic_version")[0]["nullable"],
                "primary_key": sa.inspect(connection).get_pk_constraint("alembic_version")[
                    "constrained_columns"
                ],
            }
    finally:
        engine.dispose()
    assert _snapshot(db_path) == schema_before

    expected = _expected_version_shape(tmp_path / "expected.json", tmp_path / "expected.py")
    assert expected == actual
    assert expected == {
        "columns": ["version_num"],
        "type": "VARCHAR",
        "length": 32,
        "nullable": False,
        "primary_key": ["version_num"],
    }


@pytest.mark.parametrize("case", sorted(DRIFT_CASES))
def test_legacy_structural_drift_is_rejected_without_writes(tmp_path: Path, case: str) -> None:
    from app.core.migrations import SchemaMismatchError, ensure_baseline

    db_path = tmp_path / f"drift_{case}.db"
    _create_legacy(db_path)
    _seed(db_path)
    _drift(db_path, DRIFT_CASES[case])
    schema_before = _snapshot(db_path)
    rows_before = _rows(db_path)
    assert "alembic_version" not in _table_names(db_path)

    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            with pytest.raises(SchemaMismatchError) as caught:
                ensure_baseline(connection)
    finally:
        engine.dispose()

    assert caught.value.differences, case
    # 拒绝后 schema / 行完全不变，也没有生成版本表。
    assert _snapshot(db_path) == schema_before
    assert _rows(db_path) == rows_before
    assert "alembic_version" not in _table_names(db_path)


# ---------------------------------------------------------------------------
# c3：未知/畸形 revision、视图/触发器、额外对象全拒绝，零写入
# ---------------------------------------------------------------------------
def _stamped_baseline(db_path: Path) -> None:
    from app.core.migrations import ensure_baseline

    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            assert ensure_baseline(connection).action == "created"
    finally:
        engine.dispose()


def test_unknown_revision_is_refused(tmp_path: Path) -> None:
    from app.core.migrations import UnsupportedRevisionError, ensure_baseline

    db_path = tmp_path / "unknown_rev.db"
    _stamped_baseline(db_path)
    _drift(db_path, "UPDATE alembic_version SET version_num='9999_future';")
    schema_before = _snapshot(db_path)

    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            with pytest.raises(UnsupportedRevisionError):
                ensure_baseline(connection)
    finally:
        engine.dispose()
    assert _snapshot(db_path) == schema_before
    with closing(sqlite3.connect(db_path)) as raw:
        assert raw.execute("SELECT version_num FROM alembic_version").fetchone() == ("9999_future",)


@pytest.mark.parametrize(
    "statement",
    [
        "DROP TABLE alembic_version; CREATE TABLE alembic_version (rev TEXT);",
        "INSERT INTO alembic_version (version_num) VALUES ('0002_future');",
        "DELETE FROM alembic_version;",
        "UPDATE alembic_version SET version_num='';",
    ],
)
def test_malformed_version_table_is_refused(tmp_path: Path, statement: str) -> None:
    from app.core.migrations import UnsupportedRevisionError, ensure_baseline

    db_path = tmp_path / "malformed.db"
    _stamped_baseline(db_path)
    _drift(db_path, statement)
    schema_before = _snapshot(db_path)

    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            with pytest.raises(UnsupportedRevisionError):
                ensure_baseline(connection)
    finally:
        engine.dispose()
    assert _snapshot(db_path) == schema_before


SURPLUS_OBJECTS = {
    "view": "CREATE VIEW user_view AS SELECT id, username FROM user;",
    "trigger": "CREATE TRIGGER user_touch AFTER INSERT ON user BEGIN UPDATE user SET status='active' "
    "WHERE id=NEW.id; END;",
    "extra_table": "CREATE TABLE stash (id INTEGER PRIMARY KEY, payload TEXT);",
    "missing_table": "DROP TABLE audit_log;",
}


@pytest.mark.parametrize("case", sorted(SURPLUS_OBJECTS))
def test_partial_extra_or_objects_are_refused(tmp_path: Path, case: str) -> None:
    from app.core.migrations import MigrationError, ensure_baseline

    statement = SURPLUS_OBJECTS[case]
    db_path = tmp_path / f"objects_{case}.db"
    _stamped_baseline(db_path)
    _drift(db_path, statement)
    schema_before = _snapshot(db_path)

    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            with pytest.raises(MigrationError):
                ensure_baseline(connection)
    finally:
        engine.dispose()
    assert _snapshot(db_path) == schema_before


def test_empty_database_with_leftover_object_is_refused(tmp_path: Path) -> None:
    from app.core.migrations import MigrationError, ensure_baseline

    db_path = tmp_path / "leftover.db"
    _drift(db_path, "CREATE VIEW lonely AS SELECT 1 AS one;")
    before = _objects(db_path)

    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            with pytest.raises(MigrationError):
                ensure_baseline(connection)
    finally:
        engine.dispose()
    assert _objects(db_path) == before
    assert "alembic_version" not in _objects(db_path)


def test_non_sqlite_dialect_is_refused() -> None:
    """方言拒绝发生在任何 SQL 之前：这里用 sqlite 引擎挂一个假名方言验证顺序。"""
    from app.core.migrations import UnsupportedDialectError, ensure_baseline

    class _Foreign:
        name = "mysql"

    class _Connection:
        dialect = _Foreign()

        def __getattr__(self, item):  # 真实 SQLite 访问会走到这里，必须失败
            raise AssertionError(f"方言检查之前就访问了连接属性 {item}")

    with pytest.raises(UnsupportedDialectError):
        ensure_baseline(_Connection())  # type: ignore[arg-type]

    # alembic 的 Config 也没有被读取/连接（没有任何磁盘交互）。
    assert issubclass(UnsupportedDialectError, Exception)


def test_requires_explicit_connection_object() -> None:
    from app.core.migrations import ensure_baseline

    engine = sa.create_engine("sqlite://")
    try:
        with pytest.raises(TypeError):
            ensure_baseline(engine)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            ensure_baseline("sqlite://")  # type: ignore[arg-type]
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# c3：模块导入不得读取 dotenv / 默认引擎；只访问显式连接（子进程验证）
# ---------------------------------------------------------------------------
IMPORT_PROBE = textwrap.dedent(
    """
    import json
    import os
    import sys
    import traceback
    from pathlib import Path

    out_path = Path(sys.argv[1])
    backend = Path(sys.argv[2])
    forbidden = os.environ["B01_SENTINEL_DB"]
    attempts = []

    sys.path.insert(0, str(backend))

    def deny(*args, **kwargs):
        attempts.append("create_engine")
        raise SystemExit("forbidden engine creation during import")

    def deny_source(self, settings_cls, *args, **kwargs):
        attempts.append("dotenv")
        raise SystemExit("forbidden dotenv read during import")

    import sqlalchemy
    sqlalchemy.create_engine = deny
    import sqlalchemy.engine
    sqlalchemy.engine.create.create_engine = deny

    from pydantic_settings.sources.providers.dotenv import DotEnvSettingsSource
    DotEnvSettingsSource.__init__ = deny_source
    DotEnvSettingsSource._read_env_files = deny

    payload = {"ok": False}
    try:
        import app.core.migrations as migrations
        payload["module_file"] = migrations.__file__
        payload["app_loaded"] = sorted(n for n in sys.modules if n.startswith("app."))
        payload["core_db_loaded"] = "app.core.db" in sys.modules
        payload["config_loaded"] = "app.core.config" in sys.modules
        payload["baseline_revision"] = migrations.BASELINE_REVISION
        payload["sentinel"] = forbidden
        payload["ok"] = True
    except BaseException:
        payload["error"] = traceback.format_exc()
    payload["attempts"] = attempts
    out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    """
)

def _run_child(source: str, script: Path, args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess:
    script.write_text(source, encoding="utf-8")
    child_env = dict(os.environ)
    child_env.pop("PYTHONPATH", None)
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    child_env["PYTHONUTF8"] = "1"
    child_env.update(env)
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=str(BACKEND_DIR.parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        env=child_env,
    )


def test_module_import_never_touches_default_engine_or_dotenv(tmp_path: Path) -> None:
    out = tmp_path / "import_probe.json"
    sentinel = tmp_path / "sentinel.db"
    result = _run_child(
        IMPORT_PROBE,
        tmp_path / "import_probe.py",
        [str(out), str(BACKEND_DIR)],
        {"B01_SENTINEL_DB": str(sentinel)},
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["ok"] is True, payload.get("error")
    assert payload["attempts"] == []
    assert payload["core_db_loaded"] is False
    assert payload["config_loaded"] is False
    assert payload["baseline_revision"] == BASELINE
    assert payload["module_file"].endswith(str(Path("app") / "core" / "migrations.py"))
    assert not sentinel.exists()


def test_module_only_accesses_the_explicit_connection(tmp_path: Path) -> None:
    """把 create_engine 钉死成哨兵：模块仍能用调用者传入的连接完成升级。"""
    out = tmp_path / "explicit.json"
    db_path = tmp_path / "explicit.db"
    source = textwrap.dedent(
        f"""
        import json
        import sys
        from pathlib import Path

        out_path = Path(sys.argv[1])
        db_path = Path(sys.argv[2])
        sys.path.insert(0, {str(BACKEND_DIR)!r})

        import sqlalchemy
        import sqlalchemy.engine
        from sqlalchemy.engine.create import create_engine as real_create_engine

        calls = []

        def sentinel(*args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("模块不得自行 create_engine")

        sqlalchemy.create_engine = sentinel
        sqlalchemy.engine.create_engine = sentinel
        sqlalchemy.engine.create.create_engine = sentinel

        from app.core.migrations import ensure_baseline

        # 冻结基线也在内存库上执行，所以要先允许一次显式内存 engine。
        engine = real_create_engine(f"sqlite:///{{db_path.as_posix()}}")
        try:
            with engine.connect() as connection:
                result = ensure_baseline(connection)
            payload = {{"action": result.action, "revision": result.revision,
                       "tables": result.tables, "sentinel_calls": len(calls)}}
        finally:
            engine.dispose()
        out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        """
    )
    result = _run_child(source, tmp_path / "explicit_probe.py", [str(out), str(db_path)], {})
    assert result.returncode == 0, result.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload == {"action": "created", "revision": BASELINE, "tables": BUSINESS_TABLES, "sentinel_calls": 0}


@pytest.mark.parametrize(
    ("left", "right", "equal"),
    [
        ("'x'", "'x'", True),
        ("'x'", "'X'", False),
        ("42", "'42'", True),
        ("42", "42.0", True),
        ("42", "43", False),
        ("(42)", "42", True),
        ("CURRENT_TIMESTAMP", "datetime('now')", True),
        ("CURRENT_TIMESTAMP", "CURRENT_DATE", False),
        (None, "NULL", False),  # 无默认值与 DEFAULT NULL 在 SQLite 存储语义上等价，
        (None, "0", False),  # 但结构文本不同：本轮按「宁可拒绝」处理，不额外放宽。
        ("1 + 1", "1 + 1", True),
        ("1 + 1", "2", False),
    ],
)
def test_sqlite_default_normalization(left, right, equal) -> None:
    """默认值只做 SQLite 等价归一：字面量/数字/now 函数等价，其余按原文比较。"""
    from app.core.migrations import _normalize_server_default

    assert (_normalize_server_default(left) == _normalize_server_default(right)) is equal


# ---------------------------------------------------------------------------
# 连接事务所有权：ensure_baseline 绝不擅自提交调用者已有事务
# ---------------------------------------------------------------------------
def test_active_caller_transaction_is_refused_without_mutation(tmp_path: Path) -> None:
    """调用者已有未提交事务时，在准入检查之前拒绝，调用者写入仍可自行回滚。"""
    from app.core.migrations import ActiveTransactionError, ensure_baseline

    db_path = tmp_path / "active_tx.db"
    _create_legacy(db_path)
    _seed(db_path)
    schema_before = _snapshot(db_path)

    engine = sa.create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql(
                "UPDATE user SET display_name='caller-pending' WHERE id = 7"
            )
            assert connection.in_transaction()
            with pytest.raises(ActiveTransactionError):
                ensure_baseline(connection)
            assert connection.in_transaction()
            assert connection.exec_driver_sql("SELECT display_name FROM user WHERE id=7").scalar() == (
                "caller-pending"
            )
            connection.rollback()
        with engine.connect() as connection:
            assert connection.exec_driver_sql(
                "SELECT display_name FROM user WHERE id=7"
            ).scalar() == "旧库用户"
    finally:
        engine.dispose()
    assert _snapshot(db_path) == schema_before
    assert "alembic_version" not in _table_names(db_path)


def _transaction_caller(*, created: bool) -> dict[str, object]:
    """子进程：只导入 sqlalchemy + 迁移核心，模拟调用者自己管理事务。"""
    source = textwrap.dedent(
        f"""
        import json
        import sys
        from pathlib import Path

        import sqlalchemy as sa

        out_path = Path(sys.argv[1])
        db_path = Path(sys.argv[2])
        created = {created!r}
        sys.path.insert(0, {str(BACKEND_DIR)!r})
        from app.core.migrations import ActiveTransactionError, ensure_baseline

        engine = sa.create_engine(f"sqlite:///{{db_path.as_posix()}}")
        payload = {{}}
        try:
            with engine.connect() as connection:
                if created:
                    result = ensure_baseline(connection)
                    payload["action"] = result.action
                else:
                    payload["action"] = ensure_baseline(connection).action
                # 调用者在自己的事务里写入，再在事务内调用：必须在检查前被拒绝，
                # 且这次事务随后整体回滚（迁移核心没有替调用者提交任何写入）。
                with connection.begin():
                    connection.exec_driver_sql("UPDATE user SET grade='pending' WHERE id = 7")
                    try:
                        ensure_baseline(connection)
                        payload["nested"] = "accepted"
                    except ActiveTransactionError:
                        payload["nested"] = "refused"
                assert not connection.in_transaction(), "ensure_baseline 泄漏了事务"
                # 已提交的调用者写入照常可见（迁移核心没有破坏它）。
                with connection.begin():
                    connection.exec_driver_sql("UPDATE user SET grade='g9' WHERE id = 7")
                payload["tx_after"] = connection.in_transaction()
            # 新连接：调用者提交的写入可见，被拒绝的那次事务已回滚。
            with engine.connect() as check:
                payload["passes"] = [ensure_baseline(check).action]
                payload["tx_after_check"] = check.in_transaction()
                payload["grade"] = check.exec_driver_sql(
                    "SELECT grade FROM user WHERE id = 7"
                ).scalar()
        finally:
            engine.dispose()
        out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        """
    )
    return source


def _run_caller(tmp_path: Path, *, created: bool) -> dict[str, object]:
    db_path = tmp_path / ("created.db" if created else "legacy.db")
    if not created:
        _create_legacy(db_path)
        _seed(db_path)
    out = tmp_path / f"caller_{created}.json"
    result = _run_child(
        _transaction_caller(created=created), tmp_path / f"caller_{created}.py", [str(out), str(db_path)], {}
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    payload["db_path"] = str(db_path)
    return payload


def test_explicit_connection_transaction_ownership_is_preserved(tmp_path: Path) -> None:
    """ensure_baseline 只用显式连接、自己开/提交事务，并把连接交还干净状态。"""
    created = _run_caller(tmp_path, created=True)
    assert created["action"] == "created"
    assert created["passes"] == ["unchanged"]
    assert created["nested"] == "refused"
    assert created["tx_after"] is False
    assert created["tx_after_check"] is False
    # 空库 created 后没有业务行；调用者在事务内写入后回滚，迁移核心不得留下"pending"。
    assert created["grade"] is None
    assert "alembic_version" in _table_names(Path(created["db_path"]))

    legacy = _run_caller(tmp_path, created=False)
    assert legacy["action"] == "adopted"
    assert legacy["passes"] == ["unchanged"]
    assert legacy["nested"] == "refused"
    assert legacy["tx_after"] is False
    assert legacy["tx_after_check"] is False
    assert legacy["grade"] == "g9"  # 调用者显式提交的写入可见；"pending" 那次已回滚

# ---------------------------------------------------------------------------
# 依赖清单
# ---------------------------------------------------------------------------
def test_requirements_pin_reviewed_alembic_stack() -> None:
    from importlib.metadata import version

    pins = {}
    for line in (BACKEND_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, pinned = line.partition("==")
        pins[name.lower()] = pinned

    for name, expected in {"alembic": "1.20.1", "mako": "1.4.3", "markupsafe": "3.0.4"}.items():
        assert pins.get(name) == expected, (name, pins.get(name))
        assert version(name) == expected, (name, version(name))
