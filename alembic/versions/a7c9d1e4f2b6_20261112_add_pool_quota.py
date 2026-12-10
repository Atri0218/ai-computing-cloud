"""add pool quota table

Revision ID: a7c9d1e4f2b6
Revises: e2b5d7f90341
Create Date: 2026-11-12 10:00:00.000000

配额从"直接加资源池 used_gpu"改成独立账本：
t_pool_quota 一行 = 某客户在某池的算力上限，已用量不再落列，
由 t_compute_job 实时聚合（status in queued/running）。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7c9d1e4f2b6"
down_revision: str | None = "e2b5d7f90341"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "t_pool_quota",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("pool_id", sa.BigInteger(), nullable=False, comment="资源池 ID"),
        sa.Column("customer_id", sa.BigInteger(), nullable=False, comment="客户 ID"),
        sa.Column(
            "gpu_limit", sa.Integer(), nullable=False, server_default="0", comment="GPU 上限（卡）"
        ),
        sa.Column(
            "cpu_limit", sa.Integer(), nullable=False, server_default="0", comment="CPU 上限（核）"
        ),
        sa.Column("note", sa.String(length=255), nullable=True, comment="备注"),
        sa.Column("created_by", sa.BigInteger(), nullable=True, comment="分配人（用户 ID）"),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        # 池被删时配额跟着走：配额脱离池没有意义，也不该拦住池的删除
        sa.ForeignKeyConstraint(["pool_id"], ["t_resource_pool.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["customer_id"], ["t_user.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["created_by"], ["t_user.id"], name="fk_pool_quota_created_by_user", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        # 一客户一池一条：改额度走 PATCH，避免两行相加把上限悄悄放大
        sa.UniqueConstraint("pool_id", "customer_id", name="uq_pool_quota_pool_customer"),
        comment="资源池客户配额表",
    )
    op.create_index("idx_pool_quota_customer", "t_pool_quota", ["customer_id"], unique=False)


def downgrade() -> None:
    op.drop_index("idx_pool_quota_customer", table_name="t_pool_quota")
    op.drop_table("t_pool_quota")
