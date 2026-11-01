"""资源池 Repository。"""

from __future__ import annotations

from sqlalchemy import select

from app.exceptions import NotFoundError
from app.models.resource_pool import ResourcePool
from app.repositories.base import BaseRepository


class ResourcePoolRepository(BaseRepository[ResourcePool]):
    """资源池数据访问：含容量校验相关的原子查询。"""

    model = ResourcePool
    keyword_fields = ("pool_code", "pool_name")

    async def find_available(
        self, pool_type: str | None, gpu_num: int, cpu_num: int
    ) -> ResourcePool | None:
        """调度选池：找出满足余量要求且状态可用的池（余量判断下推到数据库）。

        为什么不查出来再用 Python 过滤：并发场景下内存中的余量可能已过期，
        用 SQL 条件 + 后续的行级锁（见 service 的 with_for_update）才能保证一致性。
        """
        stmt = select(ResourcePool).where(
            ResourcePool.status == "active",
            ResourcePool.total_gpu - ResourcePool.used_gpu >= gpu_num,
            ResourcePool.total_cpu - ResourcePool.used_cpu >= cpu_num,
        )
        if pool_type:
            stmt = stmt.where(ResourcePool.pool_type == pool_type)
        stmt = stmt.order_by(ResourcePool.id).limit(1)
        return await self._session.scalar(stmt)

    async def lock_for_update(self, pool_id: int) -> ResourcePool:
        """行级锁：配额分配必须先锁池，防止超卖。"""
        stmt = select(ResourcePool).where(ResourcePool.id == pool_id).with_for_update()
        pool = await self._session.scalar(stmt)
        if pool is None:
            raise NotFoundError("资源池", pool_id)
        return pool
