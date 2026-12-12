"""双引擎并发原语与锁分类唯一权威。
idempotency._is_lock_contention 与 academics._is_lock_error 均委托本模块。
"""
from __future__ import annotations

from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

_PG_LOCK_SQLSTATES = frozenset({"55P03", "40P01"})
_SQLITE_LOCK_CODES = frozenset({5, 6})
_TEXT_MARKERS = (
    "database is locked", "database table is locked", "database is busy",
    "lock wait timeout", "lock timeout", "could not obtain lock",
    "deadlock detected", "deadlock found", "deadlock",
    "canceling statement due to lock timeout",
)


def is_lock_contention(exc: BaseException) -> bool:
    origin = getattr(exc, "orig", None) or exc
    code = getattr(origin, "pgcode", None) or getattr(origin, "sqlstate", None)
    if isinstance(code, str) and code.upper() in _PG_LOCK_SQLSTATES:
        return True
    if type(origin).__name__ in {"LockNotAvailable", "DeadlockDetected"}:
        return True
    sqlite_code = getattr(origin, "sqlite_errorcode", None)
    if isinstance(sqlite_code, int) and not isinstance(sqlite_code, bool):
        return (sqlite_code & 0xFF) in _SQLITE_LOCK_CODES
    args = getattr(origin, "args", ())
    if args and isinstance(args[0], int) and not isinstance(args[0], bool) and args[0] in {1205, 1213}:
        return True
    text = str(origin).strip().casefold()
    return any(text == m or text.startswith(m + ":") or text.startswith(m + " ") for m in _TEXT_MARKERS)


def begin_write_tx(db: Session) -> None:
    """调用方先自行 rollback（沿用既有约定）。SQLite 发字面 BEGIN IMMEDIATE
    （event-hook 测试钉死文本）；PG no-op（驱动首条 SQL 隐式 BEGIN，显式 BEGIN
    会破坏 SQLAlchemy 事务状态）；其余方言 RuntimeError。"""
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        db.execute(sql_text("BEGIN IMMEDIATE"))
    elif dialect == "postgresql":
        return
    else:
        raise RuntimeError(f"写事务原语仅实现 SQLite/PostgreSQL；当前方言 {dialect!r} 未实现")


def lock_versions_for_share(db: Session, version_ids: list[int]) -> None:
    """PG：FOR SHARE 锁引用版本行，与撤回方 UPDATE 的行写锁互斥。SQLite：整库写锁已覆盖，no-op。"""
    if db.get_bind().dialect.name != "postgresql" or not version_ids:
        return
    db.execute(
        sql_text("SELECT id FROM document_version WHERE id = ANY(:ids) FOR SHARE"),
        {"ids": sorted(set(version_ids))},
    )


def lock_import_domain(db: Session, *, user_id: int, kind: str, term: str) -> None:
    """学业导入 CAS 域锁（PG）。必须在任何 domain MAX 读取之前调用。
    advisory xact lock 覆盖「无 committed 行的首导」场景；事务级自动释放。
    SQLite：claim 的 INSERT 已拿整库写锁，no-op。"""
    if db.get_bind().dialect.name != "postgresql":
        return
    db.execute(
        sql_text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"import:{user_id}:{kind}:{term}"},
    )


def lock_sync_domain(db: Session, user_id: int) -> None:
    """Serialize all sync-domain writers, including lazy preference creation."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(sql_text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                   {"key": f"sync:{user_id}"})


def acquire_user_write_lock_in_tx(db: Session, user_id: int) -> None:
    """Acquire the sync user lock without ending the caller's transaction.

    SQLite UPDATE obtains the WAL writer reservation even after prior reads.
    PG uses the same advisory namespace as all established sync writers.
    This is the sole post-claim entry used by Agent confirmation.
    """
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        connection = db.connection()
        if not connection.connection.dbapi_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        db.execute(sql_text("UPDATE user SET id = id WHERE id = :id"), {"id": user_id})
    elif dialect == "postgresql":
        lock_sync_domain(db, user_id)
    else:
        raise RuntimeError("User write locking supports SQLite/PostgreSQL only")


def enter_user_write_tx(db: Session, user_id: int) -> None:
    """Clean entry: discard dependency reads, then hold writer + user lock.

    Call before ANY business write. Never use this after idempotency claim.
    """
    db.rollback()
    begin_write_tx(db)
    acquire_user_write_lock_in_tx(db, user_id)
