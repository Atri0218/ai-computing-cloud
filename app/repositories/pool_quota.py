"""资源池配额 Repository。"""

from __future__ import annotations

from sqlalchemy import Select, func, select

from app.models.compute_job import ComputeJob
from app.models.pool_quota import PoolQuota
from app.repositories.base import BaseRepository

# 占用额度视为"已用"的任务状态：排队中的任务同样占着池余量（submit 时预占），
# 所以配额也必须把它们算进去，否则客户可以靠"先堆一批排队任务"绕过上限。
OCCUPYING_JOB_STATUSES: tuple[str, ...] = ("queued", "running")


class PoolQuotaRepository(BaseRepository[PoolQuota]):
    """配额数据访问：单表 CRUD + 与任务表的聚合。"""

    model = PoolQuota

    async def get_by_pair(self, pool_id: int, customer_id: int) -> PoolQuota | None:
        """按 (池, 客户) 取唯一配额行；没有配额返回 None（语义由 Service 决定）。"""
        stmt = select(PoolQuota).where(
            PoolQuota.pool_id == pool_id, PoolQuota.customer_id == customer_id
        )
        return await self._session.scalar(stmt)

    async def used_by_customer(self, pool_id: int, customer_id: int) -> tuple[int, int]:
        """某客户在某池的已用额度 (gpu, cpu)，由任务表实时聚合。

        不落冗余计数列：任务有 6 种状态流转出口，任何一处漏加减都会让额度永久漂移，
        而这条 SUM 只扫一个 (pool_id, customer_id, status) 的窄范围，量级完全够。
        """
        stmt = (
            select(
                func.coalesce(func.sum(ComputeJob.gpu_num), 0),
                func.coalesce(func.sum(ComputeJob.cpu_num), 0),
            )
            .where(
                ComputeJob.pool_id == pool_id,
                ComputeJob.customer_id == customer_id,
                ComputeJob.status.in_(OCCUPYING_JOB_STATUSES),
            )
        )
        gpu, cpu = (await self._session.execute(stmt)).one()
        return int(gpu or 0), int(cpu or 0)

    async def used_by_pool(self, pool_id: int) -> dict[int, tuple[int, int]]:
        """整池的客户已用额度，一次查完给列表页填充，避免按行 N+1。"""
        stmt = (
            select(
                ComputeJob.customer_id,
                func.coalesce(func.sum(ComputeJob.gpu_num), 0),
                func.coalesce(func.sum(ComputeJob.cpu_num), 0),
            )
            .where(
                ComputeJob.pool_id == pool_id,
                ComputeJob.status.in_(OCCUPYING_JOB_STATUSES),
            )
            .group_by(ComputeJob.customer_id)
        )
        rows = (await self._session.execute(stmt)).all()
        return {int(cid): (int(gpu or 0), int(cpu or 0)) for cid, gpu, cpu in rows}

    async def limit_sum(self, pool_id: int, exclude_id: int | None = None) -> tuple[int, int]:
        """某池已分配出去的额度合计，可排除一行（改额度时排除自己）。"""
        stmt: Select[tuple[int, int]] = select(
            func.coalesce(func.sum(PoolQuota.gpu_limit), 0),
            func.coalesce(func.sum(PoolQuota.cpu_limit), 0),
        ).where(PoolQuota.pool_id == pool_id)
        if exclude_id is not None:
            stmt = stmt.where(PoolQuota.id != exclude_id)
        gpu, cpu = (await self._session.execute(stmt)).one()
        return int(gpu or 0), int(cpu or 0)
