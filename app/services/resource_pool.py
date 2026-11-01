"""资源池服务：配额分配的核心并发控制在这里。"""

from __future__ import annotations

from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import BusinessValidationError, ConflictError
from app.models.resource_pool import ResourcePool
from app.schemas.common import Page
from app.schemas.pool import (
    QuotaAllocateIn,
    ResourcePoolCreate,
    ResourcePoolOut,
    ResourcePoolUpdate,
    UtilizationPoint,
    type_total_violation,
)
from app.services.user import ensure_customer


def _usage_rate(used: int, total: int) -> float:
    """利用率计算：总量为 0 时返回 0，避免除零。"""
    return round(used / total * 100, 2) if total else 0.0


class ResourcePoolService:
    """资源池业务：池化、配额、利用率。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def list_pools(
        self,
        pagination: PaginationParams,
        *,
        pool_type: str | None = None,
        status: str | None = None,
        keyword: str | None = None,
    ) -> Page[ResourcePoolOut]:
        items, total = await self._uow.pools.paginate(
            filters={"pool_type": pool_type, "status": status},
            keyword=keyword,
            offset=pagination.offset,
            limit=pagination.limit,
            order_by="-id",
        )
        return Page(
            items=[self._to_out(item) for item in items],
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    async def get_pool(self, pool_id: int) -> ResourcePoolOut:
        pool = await self._uow.pools.get_or_raise(pool_id, "资源池")
        return self._to_out(pool)

    async def create_pool(self, payload: ResourcePoolCreate) -> ResourcePoolOut:
        if await self._uow.pools.exists(pool_code=payload.pool_code):
            raise ConflictError("资源池编码已存在")
        pool = await self._uow.pools.add(ResourcePool(**payload.model_dump()))
        await self._uow.commit()
        return self._to_out(pool)

    async def update_pool(self, pool_id: int, payload: ResourcePoolUpdate) -> ResourcePoolOut:
        pool = await self._uow.pools.get_or_raise(pool_id, "资源池")
        data = payload.model_dump(exclude_unset=True)
        # 缩容保护：总量不得小于已用量，否则利用率 > 100%
        if "total_gpu" in data and data["total_gpu"] < pool.used_gpu:
            raise ConflictError("GPU 总量不能小于已用量")
        if "total_cpu" in data and data["total_cpu"] < pool.used_cpu:
            raise ConflictError("CPU 总量不能小于已用量")
        # 改类型 = 重新划池，占用中的池改类型会让行自相矛盾（CPU 池却挂着已分配的 GPU），
        # 而调度与看板都按 pool_type 分类统计，脏类型会一路带到利用率报表。口径与删除一致。
        if (
            "pool_type" in data
            and data["pool_type"] != pool.pool_type
            and (pool.used_gpu or pool.used_cpu)
        ):
            raise ConflictError("资源池仍有占用资源，不能改类型，请先释放任务")
        # 类型与总量的绑定放在这里而不是 Schema 里：PATCH 是增量字段，只有把当前行叠上去
        # 才判得出"改成 CPU 池但仍挂着 GPU 总量"。只在请求碰到类型或总量时才校验，
        # 否则历史遗留的矛盾行会连改名都被拒。
        if data.keys() & {"pool_type", "total_gpu", "total_cpu"}:
            violation = type_total_violation(
                data.get("pool_type", pool.pool_type),
                data.get("total_gpu", pool.total_gpu),
                data.get("total_cpu", pool.total_cpu),
            )
            if violation:
                raise BusinessValidationError(violation)
        for field, value in data.items():
            setattr(pool, field, value)
        await self._uow.commit()
        return self._to_out(pool)

    async def delete_pool(self, pool_id: int) -> None:
        pool = await self._uow.pools.get_or_raise(pool_id, "资源池")
        if pool.used_gpu or pool.used_cpu:
            raise ConflictError("资源池仍有占用资源，请先释放任务")
        # 余量清零不等于可以删：t_compute_job.pool_id 是 ON DELETE RESTRICT，
        # 任务是用量与账单的事实来源，不能跟着池一起消失。先查数量，
        # 把数据库那句 1451 翻译成操作者能照做的文案，而不是让请求撞到全局 IntegrityError 兜底。
        jobs = await self._uow.jobs.count(pool_id=pool_id)
        if jobs:
            raise ConflictError(f"资源池下仍有 {jobs} 个历史任务，任务与账单需保留，不能删除该池")
        await self._uow.pools.delete(pool)
        await self._uow.commit()

    async def allocate_quota(self, payload: QuotaAllocateIn) -> ResourcePoolOut:
        """配额分配：SELECT ... FOR UPDATE 行锁 + 内存校验 + 更新，杜绝超卖。

        为什么必须加锁：两个并发请求同时读到“剩余 10 卡”会各自扣减成功，
        最终超卖。行级锁把“读余量+扣减”变成一个原子临界区。

        说明：设计文档第四章没有单独的配额表，所以这里只把余量占住、
        不落地"某客户在某池占了多少"的关系；先校验客户合法，
        避免 customer_id 变成一个被静默丢弃的摆设字段。
        """
        await ensure_customer(self._uow, payload.customer_id)
        pool = await self._uow.pools.lock_for_update(payload.pool_id)
        if pool.status != "active":
            raise ConflictError("资源池不可用")
        if pool.total_gpu - pool.used_gpu < payload.gpu_num:
            raise ConflictError("GPU 余量不足")
        if pool.total_cpu - pool.used_cpu < payload.cpu_num:
            raise ConflictError("CPU 余量不足")
        pool.used_gpu += payload.gpu_num
        pool.used_cpu += payload.cpu_num
        await self._uow.commit()
        return self._to_out(pool)

    async def utilization(self) -> list[UtilizationPoint]:
        """利用率监控：一次性返回所有池的利用率曲线数据点。"""
        pools = await self._uow.pools.list_all(order_by="id", limit=200)
        return [
            UtilizationPoint(
                pool_id=pool.id,
                pool_name=pool.pool_name,
                gpu_usage_rate=_usage_rate(pool.used_gpu, pool.total_gpu),
                cpu_usage_rate=_usage_rate(pool.used_cpu, pool.total_cpu),
            )
            for pool in pools
        ]

    def _to_out(self, pool: ResourcePool) -> ResourcePoolOut:
        """实体 -> 出参（含利用率计算字段）。"""
        return ResourcePoolOut(
            id=pool.id,
            pool_code=pool.pool_code,
            pool_name=pool.pool_name,
            pool_type=pool.pool_type,
            total_gpu=pool.total_gpu,
            used_gpu=pool.used_gpu,
            total_cpu=pool.total_cpu,
            used_cpu=pool.used_cpu,
            status=pool.status,
            created_at=pool.created_at,
            gpu_usage_rate=_usage_rate(pool.used_gpu, pool.total_gpu),
            cpu_usage_rate=_usage_rate(pool.used_cpu, pool.total_cpu),
        )
