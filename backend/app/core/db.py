"""数据库会话与基类。生产 DATABASE_URL 指向 PostgreSQL 16。"""
from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

if TYPE_CHECKING:
    from app.core.database_lifecycle import InitializationResult


class Base(DeclarativeBase):
    pass


connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
if settings.database_url.startswith("postgresql"):
    engine = create_engine(
        settings.database_url, pool_pre_ping=True, pool_size=8, max_overflow=8,
        pool_recycle=1800, connect_args=connect_args, future=True,
    )
else:
    engine = create_engine(settings.database_url, pool_pre_ping=True, connect_args=connect_args, future=True)

if settings.database_url.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - 仅 SQLite
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=8000")
        cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> "InitializationResult":
    """所有调用方共用的初始化入口：走受测迁移编排，不再 create_all。

    返回初始化结果（动作/revision/可空备份路径）；旧调用方忽略返回值仍可用。
    失败时抛出 lifecycle 异常，调用方不得继续播种或宣称就绪。
    """
    from app.core.database_lifecycle import initialize_database
    from app.db import models  # noqa: F401  确保模型注册

    return initialize_database(engine)
