"""bind pool type to totals

Revision ID: 4f9de571e9b0
Revises: e1632327d9c0
Create Date: 2026-10-26 13:43:23.319513

"""

from collections.abc import Sequence

from alembic import op

revision: str = "4f9de571e9b0"
down_revision: str | None = "e1632327d9c0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """把与类型矛盾的池归为混合池。

    清理方向只有"改类型"这一条：这些行的另一维总量上挂着真实占用（设计文档没有配额表，
    t_resource_pool.used_* 就是客户配额与在跑任务的合计数），把总量清零会让
    used_* 大于 total_*、利用率超过 100%，也会被服务端的缩容保护直接 409 拒掉。
    改了类型，容量、占用、配额、利用率一个数都不动。
    """
    op.execute(
        """
        UPDATE t_resource_pool
           SET pool_type = 'hybrid'
         WHERE (pool_type = 'gpu' AND total_cpu > 0)
            OR (pool_type = 'cpu' AND total_gpu > 0)
        """
    )


def downgrade() -> None:
    """类型是被清理掉的历史事实，迁移反推不出来：回滚只撤掉服务端校验，不回改数据。"""
