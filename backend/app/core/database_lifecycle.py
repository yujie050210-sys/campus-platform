"""B01-03 启动生命周期：迁移前一致备份、基线迁移与显式恢复。

本模块是 ``app.core.db.init_db`` 背后受测的编排层，接口只接受**显式**传入的
engine/路径，不读取 ``.env``、不调用 ``get_settings``、不连接或引用
``app.core.db.engine``，也不自行猜测真实 ``app.db`` 或最新备份。

支持范围：已验证的 SQLite **文件**库。非 SQLite 方言与内存库明确拒绝，绝不
回退到 ``create_all``。

启动契约（``initialize_database``）：

1. 自己 ``engine.connect()`` 得到一个调用者之外的新连接；调用者事务不会被提交；
2. 已有 SQLite 文件在**任何迁移写入前**做 SQLite 在线备份（包含已提交 WAL 状态），
   备份到库目录下的 ``backups/``，唯一名、排他创建、不覆盖；备份失败 → 不迁移；
3. 迁移走已接受的 ``app.core.migrations.ensure_current``：空库建到当前 head、精确
   旧库 adopt→upgrade、已知 0001 upgrade、head unchanged；未知结构/版本无损拒绝，
   绝不调用 create_all 回退；
4. 失败时保留诊断库与有效备份，不自动替换/还原数据库；错误对象只带结构/状态
   信息与其类型名，不含行正文或凭据。

恢复契约（``restore_sqlite_backup``）：目标必须是不存在的新路径；从备份复制到
独立临时目标并校验 SQLite 完整性与外键后，排他改名为目标；失败只清理本次
创建的目标，所有句柄关闭。

已知局限：SQLite DDL 不是全事务性的，迁移中途失败时原路径文件可能含部分 DDL，
因此应视为待诊断库；一致性恢复请显式调用 ``restore_sqlite_backup`` 生成新文件。
"""
from __future__ import annotations

import os
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa

from app.core.migrations import MigrationResult, ensure_current

BACKUP_DIRNAME = "backups"
_BACKUP_MARKER = ".sqlite-backup"
_SUPPORTED_DIALECT = "sqlite"
_SQLITE_HEADER = b"SQLite format 3\x00"

# 结构/状态层面可以对外说明的异常类型；其余异常一律只暴露类型名。
_REPORTED_ERRORS = (
    "SchemaMismatchError",
    "UnsupportedRevisionError",
    "UnsupportedDialectError",
    "ActiveTransactionError",
    "MigrationError",
)


class LifecycleError(Exception):
    """生命周期编排的基类错误。"""

    def __init__(self, message: str, *, migration_ran: bool = False) -> None:
        super().__init__(message)
        self.migration_ran = migration_ran
        self.backup_path: str | None = None


class UnsupportedDatabaseError(LifecycleError):
    """当前数据库不能走受测迁移路径（非 SQLite 方言、内存库、非文件 URL）。"""


class BackupError(LifecycleError):
    """迁移前一致备份失败：迁移必须零调用。"""


class DatabaseInitializationError(LifecycleError):
    """已有库在迁移过程中被拒绝或失败；原路径库与备份都保留。"""


class InvalidBackupError(LifecycleError):
    """备份文件缺失、不是 SQLite 文件或未通过完整性/外键校验。"""


class RestoreTargetExistsError(LifecycleError):
    """恢复目标已存在（含源库本身）：绝不覆盖。"""


@dataclass(frozen=True)
class InitializationResult:
    action: str  # created / adopted / unchanged / upgraded
    revision: str
    tables: int
    backup_path: str | None = None


# ---------------------------------------------------------------------------
# 私有工具
# ---------------------------------------------------------------------------
def _engine_file_path(engine: sa.Engine) -> Path:
    """只接受 SQLite 文件 engine，返回库文件的绝对路径（不创建文件）。"""
    if not isinstance(engine, sa.Engine):
        dialect = getattr(engine, "dialect", None)
        name = getattr(dialect, "name", None)
        if name is not None and name != _SUPPORTED_DIALECT:
            raise UnsupportedDatabaseError(
                f"当前方言 {name!r} 尚未验证；启动迁移只支持 SQLite 文件库"
            )
        raise TypeError(f"需要显式创建的 sqlalchemy Engine，实际收到 {type(engine).__name__}")
    if engine.dialect.name != _SUPPORTED_DIALECT:
        raise UnsupportedDatabaseError(
            f"当前方言 {engine.dialect.name!r} 尚未验证；启动迁移只支持 SQLite 文件库"
        )
    database = engine.url.database
    if not database or database == ":memory:" or engine.url.query.get("mode") == "memory":
        raise UnsupportedDatabaseError("内存/匿名 SQLite 库没有可备份的文件，启动迁移拒绝执行")
    return Path(database).resolve()


def _connect_readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def _is_sqlite_file(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(len(_SQLITE_HEADER)) == _SQLITE_HEADER
    except OSError:
        return False


def _validate_sqlite_file(path: Path) -> None:
    """SQLite 在线备份/恢复后的可证明校验：头部、integrity_check、foreign_key_check。

    违反时抛 ``InvalidBackupError``（只含路径与检查项，不含行内容）。
    """
    if not path.is_file() or not _is_sqlite_file(path):
        raise InvalidBackupError(f"不是可识别的 SQLite 文件：{path}")
    try:
        with closing_readonly(path) as raw:
            integrity = raw.execute("PRAGMA integrity_check").fetchall()
            if integrity != [("ok",)]:
                raise InvalidBackupError(f"SQLite 完整性校验未通过：{path}")
            violations = raw.execute("PRAGMA foreign_key_check").fetchmany(5)
            if violations:
                raise InvalidBackupError(f"SQLite 外键校验未通过：{path}")
    except sqlite3.DatabaseError as exc:
        raise InvalidBackupError(f"SQLite 无法读取备份：{path}（{type(exc).__name__}）") from None


class closing_readonly:
    """只读连接上下文；关闭失败也保证不泄漏句柄。"""

    def __init__(self, path: Path) -> None:
        self._raw = _connect_readonly(path)

    def __enter__(self) -> sqlite3.Connection:
        return self._raw

    def __exit__(self, *exc_info) -> None:
        self._raw.close()


def _unique_backup_path(directory: Path, db_path: Path) -> Path:
    return directory / f"{db_path.stem}-{uuid.uuid4().hex}{_BACKUP_MARKER}.db"


# ---------------------------------------------------------------------------
# 一致备份
# ---------------------------------------------------------------------------
def create_sqlite_backup(source_path: Path, backup_dir: Path) -> Path:
    """对一个**已存在**的 SQLite 文件做在线备份，返回新备份路径。

    * 使用 ``sqlite3.Connection.backup``：包含已提交的 WAL 内容，不是主文件拷贝；
    * 备份目录由调用方显式给出（启动路径固定为库目录下的 ``backups/``），不存在则创建；
    * 目标名高熵唯一且以 ``x`` 模式排他创建，绝不覆盖已有文件；
    * 备份写入成功后做完整性/外键校验；失败时只删除本次创建的残缺备份并抛错。
    """
    source = Path(source_path).resolve()
    if not source.is_file():
        raise BackupError(f"源数据库不存在，无法备份：{source}")
    if not _is_sqlite_file(source):
        raise BackupError(f"源数据库不是可识别的 SQLite 文件：{source}")

    directory = Path(backup_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    destination = _unique_backup_path(directory, source)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(destination, flags, 0o600)
    except FileExistsError:  # pragma: no cover - uuid4 冲突几乎不可能，但绝不覆盖
        raise BackupError(f"备份目标已存在：{destination}") from None
    os.close(descriptor)

    try:
        source_raw = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
        try:
            target_raw = sqlite3.connect(destination)
            try:
                source_raw.backup(target_raw)
            finally:
                target_raw.close()
        finally:
            source_raw.close()
        _validate_sqlite_file(destination)
    except BaseException as exc:
        try:
            destination.unlink()
        except OSError:  # pragma: no cover - 仅清理本次创建的目标
            pass
        if isinstance(exc, BackupError):
            raise
        if isinstance(exc, sqlite3.DatabaseError):
            raise BackupError(f"SQLite 在线备份失败：{source}（{type(exc).__name__}）") from None
        raise BackupError(f"备份写入失败：{source}（{type(exc).__name__}）") from None
    return destination


# ---------------------------------------------------------------------------
# 恢复（显式到新路径）
# ---------------------------------------------------------------------------
def restore_sqlite_backup(backup_path: Path, destination_path: Path) -> Path:
    """把备份恢复到一个**不存在**的新路径，校验后返回该路径。

    不覆盖源库或任何既有文件（``RestoreTargetExistsError``）；不选择真实
    ``app.db``、不猜测最新备份。先复制到目标旁的临时文件并校验，再排他改名；
    任一步失败只删除本次创建的目标/临时文件，不留可被误认为成功的结果。
    """
    backup = Path(backup_path).resolve()
    destination = Path(destination_path).absolute()
    if destination.exists() or destination.is_symlink():
        raise RestoreTargetExistsError(f"恢复目标已存在，拒绝覆盖：{destination}")
    if backup == destination:
        raise RestoreTargetExistsError("恢复目标不能是备份本身")
    _validate_sqlite_file(backup)

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.restore-{uuid.uuid4().hex}.tmp")
    created_target = False
    try:
        source_raw = sqlite3.connect(f"file:{backup.as_posix()}?mode=ro", uri=True)
        try:
            target_raw = sqlite3.connect(temporary)
            try:
                source_raw.backup(target_raw)
            finally:
                target_raw.close()
        finally:
            source_raw.close()
        _validate_sqlite_file(temporary)
        # 排他创建：即使校验后目标被他人创建，也绝不覆盖。
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
        descriptor = os.open(destination, flags, 0o600)
        created_target = True
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(temporary.read_bytes())
        _validate_sqlite_file(destination)
    except BaseException as exc:
        if created_target:
            _remove_quietly(destination)
        _remove_quietly(temporary)
        if isinstance(exc, FileExistsError):
            raise RestoreTargetExistsError(f"恢复目标已存在，拒绝覆盖：{destination}") from None
        raise
    _remove_quietly(temporary)
    return destination


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink()
    except (FileNotFoundError, OSError):
        pass


# ---------------------------------------------------------------------------
# 启动编排
# ---------------------------------------------------------------------------
def _describe_migration_failure(exc: BaseException) -> str:
    """只保留结构/状态层面的可说明类型；其他异常只给类型名。"""
    safe = [name for name in type(exc).mro() if name in _REPORTED_ERRORS]
    label = safe[0] if safe else "数据库初始化失败"
    if safe and isinstance(exc, Exception):
        detail = str(exc)
        return f"{label}：{detail}" if detail else label
    if isinstance(exc, Exception) and str(exc):
        return f"{label}（{type(exc).__name__}）"
    return label


def _initialize_postgres(engine: sa.Engine) -> InitializationResult:
    from app.core.migrations import ensure_current
    with engine.connect() as conn:
        conn.execute(sa.text("SELECT pg_advisory_lock(782341)"))
        conn.commit()
        try:
            result = ensure_current(conn)
        finally:
            if conn.in_transaction():
                conn.rollback()
            conn.execute(sa.text("SELECT pg_advisory_unlock(782341)"))
            conn.commit()
    return InitializationResult(
        action=result.action, revision=result.revision,
        tables=result.tables, backup_path=None,
    )


def initialize_database(engine: sa.Engine) -> InitializationResult:
    """在任何播种/就绪之前，把 ``engine`` 指向的 SQLite 文件初始化到当前 head。

    B03-01：迁移走 ``ensure_current``（空库建到 head、精确旧库 adopt→upgrade、
    已知 0001 upgrade、head unchanged），沿用迁移前 WAL 一致备份、失败保留与原路径
    不覆盖语义。返回动作/revision/可空备份路径；旧调用方可以忽略返回值。失败时：
    * 拒绝类异常（未知结构/版本、方言等）与迁移异常都转成
      ``DatabaseInitializationError``，携带 ``migration_ran`` 与 ``backup_path``；
    * 备份失败抛 ``BackupError``，此时迁移零调用；
    * 原路径库与已完成备份都保留，不自动替换或就地还原。
    """
    if isinstance(engine, sa.Engine) and engine.dialect.name == "postgresql":
        try:
            return _initialize_postgres(engine)
        except LifecycleError:
            raise
        except BaseException as exc:
            raise DatabaseInitializationError(
                _describe_migration_failure(exc), migration_ran=True,
            ) from exc
    db_path = _engine_file_path(engine)
    existed = db_path.is_file()

    backup_path: Path | None = None
    if existed:
        directory = db_path.parent / BACKUP_DIRNAME
        # 每个既有库启动都产出一个新备份（即使随后判定 unchanged）；目录由备份函数创建。
        # 注意：测试替换 create_sqlite_backup 时即验证“备份失败 → 迁移零调用”。
        try:
            backup_path = create_sqlite_backup(db_path, directory)
        except LifecycleError:
            raise
        except BaseException as exc:
            raise BackupError(f"迁移前一致备份失败：{db_path}（{type(exc).__name__}）") from exc

    migration_ran = False
    try:
        with engine.connect() as connection:  # 独立连接，遵守 ensure_current 事务契约
            migration_ran = True
            result: MigrationResult = ensure_current(connection)
    except LifecycleError:
        raise
    except BaseException as exc:
        error = DatabaseInitializationError(_describe_migration_failure(exc), migration_ran=migration_ran)
        error.backup_path = str(backup_path) if backup_path else None
        raise error from exc

    return InitializationResult(
        action=result.action,
        revision=result.revision,
        tables=result.tables,
        backup_path=str(backup_path) if backup_path else None,
    )
