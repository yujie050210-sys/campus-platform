"""B01-03 启动迁移、一致备份与恢复验收（c1–c4 的 Python 侧）。

所有数据库都是本测试 ``tmp_path`` 下的合成 SQLite 文件；每个测试自己的
engine 在 ``finally`` 里 dispose，不读取真实库、dotenv 或外部服务。

冻结契约（见 docs/superpowers/plans/2026-11-15-B01启动与恢复冻结验收.md）：

* ``initialize_database(engine)`` 自己开连接，走已接受的 ``ensure_current``（B03-01
  版本链 head）；已有库在任何写入前做 SQLite 在线备份，备份失败则不进入迁移；
* ``create_sqlite_backup`` 使用 SQLite 在线备份（包含已提交 WAL），唯一名、
  排他创建、不覆盖，关闭所有句柄；
* ``restore_sqlite_backup`` 只写到不存在的新路径，校验 integrity/FK，失败不留下
  可被误认为成功的目标，拒绝时既有文件哈希不变。
"""
from __future__ import annotations

import hashlib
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

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent
BASELINE = "0001_baseline"
HEAD = "0015_remove_community"
BUSINESS_TABLES = 45
BACKUP_DIRNAME = "backups"


# ---------------------------------------------------------------------------
# 私有库工具
# ---------------------------------------------------------------------------
def _engine(path: Path):
    return sa.create_engine(
        f"sqlite:///{path.as_posix()}", future=True, connect_args={"check_same_thread": False}
    )


def _db_file(engine) -> Path:
    """engine 指向的实际库文件（URL 里可能是相对路径）。"""
    return Path(engine.url.database).resolve()


@pytest.fixture
def private_engine(tmp_path: Path):
    engine = _engine(tmp_path / "private.db")
    try:
        yield engine
    finally:
        engine.dispose()


def _create_legacy(db_path: Path) -> None:
    """生成真实冻结 0001 结构的无版本旧库（运行 0001 静态 DDL，不 stamp）。

    B03-01：绝不用新 ``metadata.create_all`` 冒充旧结构。
    """
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    spec = importlib.util.spec_from_file_location(
        "_b03_frozen_0001_lifecycle", BACKEND_DIR / "migrations" / "versions" / "0001_baseline.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = _engine(db_path)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection)
            with connection.begin():
                with Operations.context(context):
                    module.upgrade()
    finally:
        engine.dispose()


def _seed(db_path: Path) -> dict[str, object]:
    values = {"username": "lifecycle_probe", "display_name": "合成旧库用户", "role": "student"}
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute(
            "INSERT INTO user (id, username, password_hash, role, display_name, department, grade, "
            "status, created_at) VALUES (7, ?, 'synthetic-hash', ?, ?, '计算机', '2022', 'active', "
            "'2026-01-02 03:04:05')",
            (values["username"], values["role"], values["display_name"]),
        )
        raw.execute(
            "INSERT INTO user_session (id, user_id, token_hash, csrf_token, created_at, expires_at, "
            "user_agent, ip_hint) VALUES (3, 7, 'synthetic-token', 'synthetic-csrf', "
            "'2026-01-02 03:04:05', '2026-02-02 03:04:05', 'pytest-agent', '127.0.0.1')"
        )
        raw.execute(
            "INSERT INTO study_plan (id, owner_id, title, goal, start_date, end_date, daily_minutes, "
            "status, version, created_at, updated_at) VALUES (11, 7, '合成计划', '合成目标', "
            "'2026-01-01', '2026-03-01', 45, 'active', 4, '2026-01-02 03:04:05', "
            "'2026-01-03 00:00:00')"
        )
        raw.commit()
    return values


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _snapshot(db_path: Path) -> list[tuple]:
    with closing(sqlite3.connect(db_path)) as raw:
        return sorted(
            raw.execute("SELECT type, name, tbl_name, sql FROM sqlite_master").fetchall(),
            key=lambda row: (row[0], row[1]),
        )


def _user_row(db_path: Path) -> tuple:
    with closing(sqlite3.connect(db_path)) as raw:
        return raw.execute(
            "SELECT id, username, role, display_name, grade FROM user WHERE id = 7"
        ).fetchone()


def _revision(db_path: Path) -> list[tuple]:
    with closing(sqlite3.connect(db_path)) as raw:
        exists = raw.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version'"
        ).fetchone()
        if not exists:
            return []
        return raw.execute("SELECT version_num FROM alembic_version").fetchall()


def _business_tables(db_path: Path) -> set[str]:
    with closing(sqlite3.connect(db_path)) as raw:
        return {
            row[0]
            for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if not row[0].startswith("sqlite_") and row[0] != "alembic_version"
        }


def _backups(db_path: Path) -> list[Path]:
    folder = db_path.parent / BACKUP_DIRNAME
    return sorted(folder.iterdir()) if folder.is_dir() else []


def _enable_wal_with_committed_row(db_path: Path) -> None:
    """让原库处于 WAL 且有一行只存在于 WAL 的已提交写入。

    连接一直保持打开，避免 checkpoint 把 WAL 折叠回主文件；随后关闭，
    此时主文件可能仍是旧状态，备份必须依赖 SQLite 在线备份才能拿到这行。
    """
    raw = sqlite3.connect(db_path)
    try:
        assert raw.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() == "wal"
        raw.execute("PRAGMA wal_autocheckpoint=0")
        raw.execute(
            "INSERT INTO user (id, username, password_hash, role, display_name, department, grade, "
            "status, created_at) VALUES (9, 'wal_probe', 'synthetic-hash', 'student', 'WAL 合成用户', "
            "'外国语', '2023', 'active', '2026-01-04 05:06:07')"
        )
        raw.commit()
    finally:
        raw.close()


# ---------------------------------------------------------------------------
# c1 启动顺序
# ---------------------------------------------------------------------------
def test_initialize_empty_file_creates_current_head(private_engine) -> None:
    from app.core.database_lifecycle import initialize_database

    db_path = _db_file(private_engine)
    assert not db_path.exists()

    result = initialize_database(private_engine)

    assert result.action == "created"
    assert result.revision == HEAD
    assert result.tables == BUSINESS_TABLES
    assert result.backup_path is None  # 新库没有需要快照的既有数据
    assert _revision(db_path) == [(HEAD,)]
    assert len(_business_tables(db_path)) == BUSINESS_TABLES


def test_initialize_exact_legacy_is_adopted_and_backed_up(tmp_path: Path) -> None:
    from app.core.database_lifecycle import initialize_database

    db_path = tmp_path / "legacy.db"
    _create_legacy(db_path)
    _seed(db_path)
    before_rows = _user_row(db_path)
    engine = _engine(db_path)
    try:
        result = initialize_database(engine)
    finally:
        engine.dispose()

    assert result.action == "adopted"
    assert result.revision == HEAD
    assert _revision(db_path) == [(HEAD,)]
    assert _user_row(db_path) == before_rows  # 关联行保留

    assert result.backup_path is not None
    backup = Path(result.backup_path)
    assert backup.is_file()
    assert backup.parent == db_path.parent / BACKUP_DIRNAME
    assert _user_row(backup) == before_rows
    assert "alembic_version" not in _business_tables(backup)
    assert _revision(backup) == []


def test_repeated_initialize_is_unchanged_and_each_gets_unique_backup(private_engine) -> None:
    from app.core.database_lifecycle import initialize_database

    db_path = _db_file(private_engine)
    first = initialize_database(private_engine)
    assert first.backup_path is None
    assert _backups(db_path) == []

    second = initialize_database(private_engine)
    third = initialize_database(private_engine)

    assert (first.action, second.action, third.action) == ("created", "unchanged", "unchanged")
    assert second.backup_path is not None and third.backup_path is not None
    paths = {Path(second.backup_path), Path(third.backup_path)}
    assert len(paths) == 2  # 每次既有库启动都得到新的唯一备份，不覆盖
    assert set(_backups(db_path)) == paths


def test_initialize_requires_explicit_engine_and_sqlite_file() -> None:
    from app.core.database_lifecycle import UnsupportedDatabaseError, initialize_database

    with pytest.raises(TypeError):
        initialize_database("sqlite:///nope.db")  # 不接受 URL 字符串
    with pytest.raises(TypeError):
        initialize_database(None)

    memory = sa.create_engine("sqlite://", future=True)
    try:
        with pytest.raises(UnsupportedDatabaseError):
            initialize_database(memory)  # 内存库没有可备份的文件
    finally:
        memory.dispose()

    class FakeEngine:
        """只需通过 engine 类型/方言门禁，不会真正连接。"""

        url = sa.engine.make_url("mysql+pymysql://u:p@127.0.0.1:3306/never")

        class dialect:  # noqa: N801
            name = "mysql"

    with pytest.raises(UnsupportedDatabaseError):
        initialize_database(FakeEngine())


def test_init_db_and_app_startup_use_migration_core(client, b01_db_path: Path) -> None:
    """真实 ``app.main`` startup 走 Alembic 版本链到当前 head；不用 create_all 回退。"""
    with closing(sqlite3.connect(b01_db_path)) as raw:
        assert raw.execute("SELECT version_num FROM alembic_version").fetchall() == [(HEAD,)]
        names = {
            row[0]
            for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if not row[0].startswith("sqlite_") and row[0] != "alembic_version"
        }
    assert len(names) == BUSINESS_TABLES
    response = client.get("/health/ready")
    assert response.status_code == 200
    assert response.json()["database"] == "up"


def test_init_db_keeps_old_caller_contract() -> None:
    from app.core.db import init_db

    result = init_db()
    assert result.revision == HEAD  # 返回可被忽略的初始化结果


def test_no_create_all_fallback_in_lifecycle_source() -> None:
    source = (BACKEND_DIR / "app" / "core" / "database_lifecycle.py").read_text(encoding="utf-8")
    assert ".create_all(" not in source
    db_source = (BACKEND_DIR / "app" / "core" / "db.py").read_text(encoding="utf-8")
    assert ".create_all(" not in db_source


# ---------------------------------------------------------------------------
# c2 一致备份 / 恢复
# ---------------------------------------------------------------------------
def test_backup_includes_committed_wal_rows_and_restores(tmp_path: Path) -> None:
    from app.core.database_lifecycle import create_sqlite_backup, restore_sqlite_backup

    db_path = tmp_path / "wal.db"
    _create_legacy(db_path)
    _seed(db_path)
    _enable_wal_with_committed_row(db_path)
    assert _user_row(db_path)[0] == 7
    wal_row = (9, "wal_probe", "student", "WAL 合成用户", "2023")

    backup = create_sqlite_backup(db_path, db_path.parent / BACKUP_DIRNAME)
    assert backup.is_file()
    with closing(sqlite3.connect(backup)) as raw:
        assert raw.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert raw.execute("PRAGMA foreign_key_check").fetchall() == []
        assert (
            raw.execute(
                "SELECT id, username, role, display_name, grade FROM user WHERE id = 9"
            ).fetchone()
            == wal_row
        )
        assert raw.execute("SELECT COUNT(*) FROM user_session").fetchone() == (1,)

    target = tmp_path / "restored" / "copy.db"
    returned = restore_sqlite_backup(backup, target)
    assert returned == target
    with closing(sqlite3.connect(target)) as raw:
        assert raw.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert raw.execute("SELECT username, grade FROM user WHERE id = 7").fetchone() == (
            "lifecycle_probe",
            "2022",
        )
        assert raw.execute("SELECT display_name FROM user WHERE id = 9").fetchone() == (
            "WAL 合成用户",
        )
        assert raw.execute("SELECT COUNT(*) FROM study_plan").fetchone() == (1,)

    # 句柄全部关闭：备份与目标都能立即删除。
    backup.unlink()
    target.unlink()
    assert not backup.exists() and not target.exists()


def test_backup_snapshot_is_taken_before_migration_writes(tmp_path: Path, monkeypatch) -> None:
    """启动顺序：已有库先快照（无版本表、原行都在），之后才发生迁移写入。"""
    from app.core import database_lifecycle as lifecycle

    db_path = tmp_path / "ordered.db"
    _create_legacy(db_path)
    _seed(db_path)
    observed: list[dict[str, object]] = []
    original_backup = lifecycle.create_sqlite_backup

    def spy(source, directory):  # noqa: ANN001
        path = original_backup(source, directory)
        observed.append({"backup": path, "revision": _revision(path)})
        return path

    monkeypatch.setattr(lifecycle, "create_sqlite_backup", spy)
    engine = _engine(db_path)
    try:
        result = lifecycle.initialize_database(engine)
    finally:
        engine.dispose()

    assert len(observed) == 1
    assert observed[0]["revision"] == []  # 快照里还没有版本写入
    assert result.action == "adopted"
    assert _revision(db_path) == [(HEAD,)]


def test_backup_names_are_unique_and_never_overwrite(tmp_path: Path) -> None:
    from app.core.database_lifecycle import create_sqlite_backup

    db_path = tmp_path / "unique.db"
    _create_legacy(db_path)
    first = create_sqlite_backup(db_path, tmp_path / BACKUP_DIRNAME)
    first_hash = _sha256(first)
    second = create_sqlite_backup(db_path, tmp_path / BACKUP_DIRNAME)

    assert first != second
    assert first.parent == second.parent == (tmp_path / BACKUP_DIRNAME).resolve()
    assert _sha256(first) == first_hash
    assert set(_backups(db_path)) == {first, second}


def test_restore_refuses_existing_destination_without_touching_it(tmp_path: Path) -> None:
    from app.core.database_lifecycle import (
        RestoreTargetExistsError,
        create_sqlite_backup,
        restore_sqlite_backup,
    )

    db_path = tmp_path / "source.db"
    _create_legacy(db_path)
    _seed(db_path)
    backup = create_sqlite_backup(db_path, tmp_path / BACKUP_DIRNAME)
    source_hash = _sha256(db_path)

    with pytest.raises(RestoreTargetExistsError):
        restore_sqlite_backup(backup, db_path)  # 不覆盖源库
    assert _sha256(db_path) == source_hash

    existing = tmp_path / "existing.db"
    existing.write_bytes(b"not-a-database")
    existing_hash = _sha256(existing)
    with pytest.raises(RestoreTargetExistsError):
        restore_sqlite_backup(backup, existing)
    assert _sha256(existing) == existing_hash
    assert existing.read_bytes() == b"not-a-database"


def test_corrupt_backup_is_refused_and_creates_no_target(tmp_path: Path) -> None:
    from app.core.database_lifecycle import InvalidBackupError, restore_sqlite_backup

    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"SQLite format 3\x00" + os.urandom(4096))
    target = tmp_path / "restored.db"

    with pytest.raises(InvalidBackupError):
        restore_sqlite_backup(corrupt, target)
    assert not target.exists()
    assert list(tmp_path.iterdir()) == [corrupt]

    missing = tmp_path / "missing.db"
    with pytest.raises(InvalidBackupError):
        restore_sqlite_backup(missing, target)
    assert not target.exists()


def test_restore_cleans_owned_target_when_integrity_fails(tmp_path: Path, monkeypatch) -> None:
    """复制成功但校验失败：只清理本次创建的目标，不留半成品。"""
    from app.core import database_lifecycle as lifecycle

    db_path = tmp_path / "source.db"
    _create_legacy(db_path)
    backup = lifecycle.create_sqlite_backup(db_path, tmp_path / BACKUP_DIRNAME)
    target = tmp_path / "failed" / "target.db"

    monkeypatch.setattr(lifecycle, "_validate_sqlite_file", lambda path: (_ for _ in ()).throw(
        lifecycle.InvalidBackupError("injected validation failure")
    ))
    with pytest.raises(lifecycle.InvalidBackupError):
        lifecycle.restore_sqlite_backup(backup, target)
    assert not target.exists()
    assert not target.parent.exists()
    assert backup.is_file()


# ---------------------------------------------------------------------------
# c3 失败保留
# ---------------------------------------------------------------------------
def test_unknown_schema_is_refused_without_writes_and_backup_kept(tmp_path: Path) -> None:
    from app.core.database_lifecycle import DatabaseInitializationError, initialize_database

    db_path = tmp_path / "drifted.db"
    _create_legacy(db_path)
    _seed(db_path)
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("ALTER TABLE user ADD COLUMN unexpected TEXT")
        raw.execute("UPDATE user SET unexpected='x' WHERE id = 7")
        raw.commit()
    before = _snapshot(db_path)
    before_row = _user_row(db_path)

    engine = _engine(db_path)
    try:
        with pytest.raises(DatabaseInitializationError) as caught:
            initialize_database(engine)
    finally:
        engine.dispose()

    error = caught.value
    assert _snapshot(db_path) == before  # 原 schema/行不变
    assert _user_row(db_path) == before_row
    assert "alembic_version" not in _business_tables(db_path)
    assert error.backup_path is not None and Path(error.backup_path).is_file()
    assert error.migration_ran is True  # 检查确实执行过（拒绝发生在写入前）
    assert "synthetic-hash" not in str(error) and "lifecycle_probe" not in str(error)


def test_backup_failure_prevents_any_migration(tmp_path: Path, monkeypatch) -> None:
    from app.core import database_lifecycle as lifecycle
    from app.core.migrations import ensure_current

    db_path = tmp_path / "legacy.db"
    _create_legacy(db_path)
    _seed(db_path)
    before = _snapshot(db_path)
    calls: list[object] = []

    def failing_backup(*args, **kwargs):  # noqa: ANN001
        raise lifecycle.BackupError("injected backup failure")

    def spying_migration(*args, **kwargs):  # noqa: ANN001
        calls.append(args)
        return ensure_current(*args, **kwargs)

    monkeypatch.setattr(lifecycle, "create_sqlite_backup", failing_backup)
    monkeypatch.setattr(lifecycle, "ensure_current", spying_migration)

    engine = _engine(db_path)
    try:
        with pytest.raises(lifecycle.BackupError) as caught:
            lifecycle.initialize_database(engine)
    finally:
        engine.dispose()

    assert calls == []
    assert caught.value.migration_ran is False
    assert caught.value.backup_path is None
    assert _snapshot(db_path) == before
    assert "alembic_version" not in _business_tables(db_path)


def test_injected_mid_upgrade_failure_stops_startup(tmp_path: Path, monkeypatch) -> None:
    """合成注入：升级中途失败时 startup 失败、seed 零调用、备份仍可恢复。"""
    from app.core import database_lifecycle as lifecycle

    db_path = tmp_path / "mid.db"
    _create_legacy(db_path)
    _seed(db_path)
    before_row = _user_row(db_path)
    original = lifecycle.ensure_current

    def failing(connection):  # noqa: ANN001
        original(connection)  # 真实写入到 head（合成注入点：真实链 0001→0002 完成后注入失败）
        raise RuntimeError("injected mid-upgrade failure")

    monkeypatch.setattr(lifecycle, "ensure_current", failing)

    engine = _engine(db_path)
    try:
        with pytest.raises(lifecycle.DatabaseInitializationError) as caught:
            lifecycle.initialize_database(engine)
    finally:
        engine.dispose()

    error = caught.value
    assert error.migration_ran is True
    assert error.backup_path is not None
    backup = Path(error.backup_path)
    assert _user_row(backup) == before_row  # 备份是迁移前的完整一致副本
    assert db_path.is_file()  # 故障库原路径保留，不自动覆盖/还原

    restored = tmp_path / "restore" / "rehearsed.db"
    lifecycle.restore_sqlite_backup(backup, restored)
    assert _user_row(restored) == before_row


def test_unknown_revision_is_refused(tmp_path: Path) -> None:
    from app.core.database_lifecycle import DatabaseInitializationError, initialize_database

    db_path = tmp_path / "revision.db"
    _create_legacy(db_path)
    _seed(db_path)
    with closing(sqlite3.connect(db_path)) as raw:
        raw.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, PRIMARY KEY (version_num))")
        raw.execute("INSERT INTO alembic_version VALUES ('9999_future')")
        raw.commit()
    before = _snapshot(db_path)

    engine = _engine(db_path)
    try:
        with pytest.raises(DatabaseInitializationError) as caught:
            initialize_database(engine)
    finally:
        engine.dispose()

    assert _snapshot(db_path) == before
    assert _revision(db_path) == [("9999_future",)]
    assert caught.value.backup_path is not None


def _run_child(source: str, script: Path, args: list[str]) -> subprocess.CompletedProcess:
    script.write_text(source, encoding="utf-8")
    child_env = dict(os.environ)
    child_env.pop("PYTHONPATH", None)
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    child_env["PYTHONUTF8"] = "1"
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=str(PROJECT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        env=child_env,
    )


STARTUP_PROBE = textwrap.dedent(
    """
    import json
    import sys
    from pathlib import Path

    import sqlalchemy as sa

    out_path = Path(sys.argv[1])
    db_path = Path(sys.argv[2])
    sys.path.insert(0, sys.argv[3])
    payload = {"seeded": 0, "ready_attempts": 0}

    import app.main as main_module
    from app.core import database_lifecycle

    class Exploding:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("injected mid-upgrade failure")

    database_lifecycle.ensure_current = Exploding

    def fake_seed():
        payload["seeded"] += 1

    import app.db.seed as seed_module
    seed_module.seed_demo_data = fake_seed

    # 让本进程读取合成库，并把 demo 播种打开：失败时必须一次都不播。
    from app.core.db import engine
    assert str(engine.url.database).replace("\\\\", "/") == db_path.as_posix()

    from fastapi.testclient import TestClient
    from app.main import create_app
    app = create_app(startup_context={'port': 8000, 'testing': True, 'demo': True, 'allow_create': True})

    try:
        with TestClient(app, base_url='http://127.0.0.1:8000') as client:
            payload["ready_attempts"] += 1
            payload["status"] = client.get("/health/ready").status_code
    except BaseException as exc:
        payload["startup_error"] = type(exc).__name__
    payload["engine_disposed"] = True
    out_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    """
)


def test_startup_failure_skips_seed_and_ready(tmp_path: Path) -> None:
    """真实 app startup（子进程）：迁移失败就抛错，seed/ready 都不发生。"""
    db_path = tmp_path / "startup" / "app.db"
    db_path.parent.mkdir(parents=True)
    _create_legacy(db_path)
    _seed(db_path)
    out = tmp_path / "startup.json"
    child_env = {
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "DEMO_MODE": "true",
        "MODEL_PROVIDER": "mock",
        "FILE_STORAGE_ROOT": str(tmp_path / "files"),
        "FRONTEND_DIST": str(tmp_path / "missing-frontend"),
    }
    script = tmp_path / "startup_probe.py"
    script.write_text(STARTUP_PROBE, encoding="utf-8")
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.update(child_env)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    result = subprocess.run(
        [sys.executable, str(script), str(out), str(db_path), str(BACKEND_DIR)],
        cwd=str(tmp_path),  # 不在项目根，避免任何真实 .env
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["startup_error"] == "DatabaseInitializationError"
    assert payload["seeded"] == 0
    assert payload["ready_attempts"] == 0
    assert db_path.is_file()
    assert (db_path.parent / BACKUP_DIRNAME).is_dir()


# ---------------------------------------------------------------------------
# c4 桌面与回归：sidecar 打包声明迁移资源（源码级证据，不是打包验收）
# ---------------------------------------------------------------------------
def test_sidecar_build_declares_migration_resources() -> None:
    script = (PROJECT_DIR / "desktop" / "scripts" / "build-sidecar.mjs").read_text(encoding="utf-8")
    assert '"--add-data"' in script
    assert "${migrations};migrations" in script
    assert '"--collect-submodules"' in script
    assert '"alembic"' in script
    assert "SIDECAR_OUT_ROOT" in script  # 隔离输出参数，默认行为不变
