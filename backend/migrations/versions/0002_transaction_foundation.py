"""事务底座：幂等存储复合主键与失效语义字段（B03-01）。

Revision ID: 0002_transaction_foundation
Revises: 0001_baseline
Create Date: 2026-11-16

本文件是**静态 DDL**：所有列/约束显式写出，绝不引用 ``Base``、``app.db.models``
或任何运行时业务 metadata。``sa.MetaData()`` 只是描述静态 copy_from 表所需的
本地容器，与应用 metadata 无关。

升级：``mutation_record`` 没有任何入向外键引用，用 SQLite batch 重建——
主键由全局 ``key`` 改为 ``(user_id, action, key)``，新增 ``status``（非空默认
active）、``expires_at``（可空）、``resource_refs_json``（非空默认 []）。全部旧
列、旧行与原 ``created_at`` 逐字段保留；``ix_mutation_record_user_id`` 保留。

降级：全局 ``key`` 主键要求 key 全表唯一。若存在重复 key（跨用户/跨动作），
回退必然合并丢行，因此**显式拒绝**，不静默合并；备份恢复才是本项目承诺的回退
路径。仅在 key 仍全表唯一时才无损还原旧结构。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_transaction_foundation"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


# 0001 冻结的 mutation_record 旧结构（静态描述，供 batch copy_from 精确重建）。
_OLD_TABLE = sa.Table(
    "mutation_record",
    sa.MetaData(),
    sa.Column("key", sa.String(length=80), nullable=False),
    sa.Column("user_id", sa.Integer(), nullable=False),
    sa.Column("action", sa.String(length=48), nullable=False),
    sa.Column("request_hash", sa.String(length=64), nullable=False),
    sa.Column("result_json", sa.Text(), nullable=False),
    sa.Column("created_at", sa.DateTime(), nullable=False),
)

# 0002 新结构（静态描述，供降级 batch copy_from）。
_NEW_TABLE = sa.Table(
    "mutation_record",
    sa.MetaData(),
    sa.Column("key", sa.String(length=80), nullable=False),
    sa.Column("user_id", sa.Integer(), nullable=False),
    sa.Column("action", sa.String(length=48), nullable=False),
    sa.Column("request_hash", sa.String(length=64), nullable=False),
    sa.Column("result_json", sa.Text(), nullable=False),
    sa.Column("created_at", sa.DateTime(), nullable=False),
    sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
    sa.Column("expires_at", sa.DateTime(), nullable=True),
    sa.Column("resource_refs_json", sa.Text(), nullable=False, server_default="[]"),
    sa.PrimaryKeyConstraint("user_id", "action", "key", name="pk_mutation_record"),
)


def upgrade() -> None:
    # copy_from 给出旧列集合；batch 重建时按列搬数据，新增列取 server default。
    # 旧表随 DROP TABLE 移除其索引，这里显式重建保留的 user_id 索引。
    with op.batch_alter_table("mutation_record", copy_from=_OLD_TABLE, recreate="always") as batch_op:
        batch_op.add_column(sa.Column("status", sa.String(length=16), nullable=False, server_default="active"))
        batch_op.add_column(sa.Column("expires_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("resource_refs_json", sa.Text(), nullable=False, server_default="[]"))
        batch_op.create_primary_key("pk_mutation_record", ["user_id", "action", "key"])
        batch_op.create_index("ix_mutation_record_user_id", ["user_id"])


def downgrade() -> None:
    # 全局 key 主键要求 key 全表唯一；重复 key 无法无损回退，显式拒绝（不读业务正文，
    # 只取聚合计数）。调用方事务内抛出 → 整体回滚，结构与行不变。
    bind = op.get_bind()
    duplicates = bind.execute(
        sa.text("SELECT COUNT(*) FROM (SELECT key FROM mutation_record GROUP BY key HAVING COUNT(*) > 1)")
    ).scalar()
    if duplicates:
        raise RuntimeError(
            f"0002 downgrade 拒绝：存在 {duplicates} 个重复 key，回退全局 key 主键会合并丢行；"
            "请用迁移前备份恢复（restore_sqlite_backup）"
        )
    with op.batch_alter_table("mutation_record", copy_from=_NEW_TABLE, recreate="always") as batch_op:
        batch_op.drop_column("status")
        batch_op.drop_column("expires_at")
        batch_op.drop_column("resource_refs_json")
        batch_op.drop_constraint("pk_mutation_record", type_="primary")
        batch_op.create_primary_key("pk_mutation_record_old", ["key"])
        batch_op.create_index("ix_mutation_record_user_id", ["user_id"])