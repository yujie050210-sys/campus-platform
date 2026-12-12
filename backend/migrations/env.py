"""Alembic 环境：只使用调用者显式传入的 SQLAlchemy Connection。

本文件不读取 .env、不构造 URL、不调用 ``create_engine``，也不回退到
``app.core.db.engine``。connection 由 ``Config.attributes["connection"]``
显式提供（见 ``app.core.migrations``）。缺少连接直接报错，绝不自行连接。

历史 revision 只包含冻结 DDL；本文件以 ``target_metadata=None`` 运行，不触碰
Base.metadata。
"""
from __future__ import annotations

from alembic import context
from sqlalchemy import Connection

CONNECTION_ATTRIBUTE = "connection"


def _require_connection() -> Connection:
    connection = context.config.attributes.get(CONNECTION_ATTRIBUTE)
    if not isinstance(connection, Connection):
        raise RuntimeError(
            "Alembic 需要一个显式传入的 SQLAlchemy Connection"
            "（Config.attributes['connection']），本环境不会自行连接数据库"
        )
    return connection


def run_migrations_offline() -> None:
    # 离线模式同样只接受调用者显式给出的 url 字符串。
    url = context.config.get_main_option("sqlalchemy.url")
    if not url:
        raise RuntimeError("离线模式必须显式提供 sqlalchemy.url")
    context.configure(url=url, literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = _require_connection()
    # SQLite 的 pysqlite 驱动在 DDL 前不会自动 BEGIN；多 revision 迁移若中途
    # 拒绝（如 0002 降级遇到重复 key），已执行的 DDL 会残留。调用方尚未在
    # DBAPI 层开启事务时显式 BEGIN，让整条迁移链（含 DDL）原子回滚。
    if (
        connection.dialect.name == "sqlite"
        and not connection.connection.dbapi_connection.in_transaction
    ):
        connection.exec_driver_sql("BEGIN")
    context.configure(
        connection=connection,
        target_metadata=None,
        literal_binds=False,
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
