"""任务计划开始时刻：纯加列（B05-01）。

Revision ID: 0003_task_planned_start_time
Revises: 0002_transaction_foundation
Create Date: 2026-11-17

本文件是**静态 DDL**：不引用 ``Base``、``app.db.models`` 或任何运行时业务
metadata，也不重建表。升级只执行一条 ``ALTER TABLE study_task ADD COLUMN``，
既有行取 NULL；降级只删除该列。0001/0002 逐字节不变。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_task_planned_start_time"
down_revision = "0002_transaction_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 纯加列：可空 TIME，既有行 planned_start_time 全为 NULL，其他列不动。
    op.add_column("study_task", sa.Column("planned_start_time", sa.Time(), nullable=True))


def downgrade() -> None:
    op.drop_column("study_task", "planned_start_time")
