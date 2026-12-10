"""资源池服务：配额分配的核心并发控制在这里。"""

from __future__ import annotations

from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import BusinessValidationError, ConflictError
from app.models.pool_quota import PoolQuota
from app.models.resource_pool import ResourcePool
from app.schemas.common import Page
from app.schemas.pool import (
    QuotaAllocateIn,
    QuotaOut,
    QuotaUpdateIn,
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

    async def allocate_quota(
        self, payload: QuotaAllocateIn, *, created_by: int | None = None
    ) -> QuotaOut:
        """配额分配：给 (池, 客户) 落一条上限记录。

        与改造前的关键区别：**不再动 pool.used_gpu/used_cpu**。
        以前这里只是把池余量加上去，客户归属校验完就丢掉了，于是
        「谁占了多少」查不到、「回收」无从谈起，而任务提交时又会再扣一次，
        池子越用越满。现在池占用只由任务驱动，配额只回答"这个客户最多能占多少"。

        并发：先对池行 FOR UPDATE。两个分配请求同时读到「已分 80 / 总量 100」，
        各自再加 80 就会切出 160 卡——配额总和是跨行的约束，
        只锁配额行锁不住"合计"，必须锁池这一层的父行。
        """
        await ensure_customer(self._uow, payload.customer_id)
        pool = await self._uow.pools.lock_for_update(payload.pool_id)
        if pool.status != "active":
            raise ConflictError("资源池不可用")
        if await self._uow.pool_quotas.get_by_pair(payload.pool_id, payload.customer_id):
            raise ConflictError("该客户在此资源池已有配额，请直接调整额度")
        await self._assert_quota_capacity(pool, payload.gpu_limit, payload.cpu_limit)
        quota = await self._uow.pool_quotas.add(
            PoolQuota(
                pool_id=payload.pool_id,
                customer_id=payload.customer_id,
                gpu_limit=payload.gpu_limit,
                cpu_limit=payload.cpu_limit,
                note=payload.note,
                created_by=created_by,
            )
        )
        # 出参在 commit 之前组装：commit 会把实例标记为过期，之后再读 created_at
        # 会触发同步惰性加载，在异步会话里就是 MissingGreenlet。先拷贝成 Pydantic
        # 对象再提交，异常时也不会返回一个"看着成功其实回滚了"的结果。
        out = (await self._quota_outs([quota]))[0]
        await self._uow.commit()
        return out

    async def list_quotas(
        self,
        pagination: PaginationParams,
        *,
        pool_id: int | None = None,
        customer_id: int | None = None,
    ) -> Page[QuotaOut]:
        """配额列表：带已用/剩余，页面直接渲染，不用自己再拉一遍任务。"""
        quotas, total = await self._uow.pool_quotas.paginate(
            filters={"pool_id": pool_id, "customer_id": customer_id},
            offset=pagination.offset,
            limit=pagination.limit,
            order_by="-id",
        )
        return Page(
            items=await self._quota_outs(quotas),
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    async def update_quota(self, quota_id: int, payload: QuotaUpdateIn) -> QuotaOut:
        """调整额度：可以调高也可以调低，但不能调到已用量以下。

        下限由这里判而不是 Schema：PATCH 只带增量字段，schema 看不到当前占用了多少。
        改低到已用以下会让"已用 > 上限"这种自相矛盾的行进库，页面从此一直红。
        """
        quota = await self._uow.pool_quotas.get_or_raise(quota_id, "配额")
        pool = await self._uow.pools.lock_for_update(quota.pool_id)
        data = payload.model_dump(exclude_unset=True)
        gpu_limit = data.get("gpu_limit", quota.gpu_limit)
        cpu_limit = data.get("cpu_limit", quota.cpu_limit)
        used_gpu, used_cpu = await self._uow.pool_quotas.used_by_customer(
            quota.pool_id, quota.customer_id
        )
        if gpu_limit < used_gpu:
            raise ConflictError(f"该客户当前已占用 {used_gpu} 卡，GPU 上限不能低于已用量")
        if cpu_limit < used_cpu:
            raise ConflictError(f"该客户当前已占用 {used_cpu} 核，CPU 上限不能低于已用量")
        await self._assert_quota_capacity(pool, gpu_limit, cpu_limit, exclude_id=quota.id)
        for field, value in data.items():
            setattr(quota, field, value)
        # 同 allocate：commit 前先组装出参，避开过期实例
        out = (await self._quota_outs([quota]))[0]
        await self._uow.commit()
        return out

    async def delete_quota(self, quota_id: int) -> None:
        """回收配额：删掉上限记录，池容量回到"未分配"。

        仍有任务占用时不许删：删完这个客户就变成"无配额=不限制"，
        等于在别人还在跑的时候把闸门整个拆掉。先等任务结单或先调低额度。
        """
        quota = await self._uow.pool_quotas.get_or_raise(quota_id, "配额")
        await self._uow.pools.lock_for_update(quota.pool_id)
        used_gpu, used_cpu = await self._uow.pool_quotas.used_by_customer(
            quota.pool_id, quota.customer_id
        )
        if used_gpu or used_cpu:
            raise ConflictError(
                f"该客户在此池仍有 {used_gpu} 卡 / {used_cpu} 核在排队或运行，请先结单再回收配额"
            )
        await self._uow.pool_quotas.delete(quota)
        await self._uow.commit()

    async def _assert_quota_capacity(
        self,
        pool: ResourcePool,
        gpu_limit: int,
        cpu_limit: int,
        *,
        exclude_id: int | None = None,
    ) -> None:
        """该池已分配额度 + 本次 ≤ 池总量。

        比的是"上限之和"而不是"已用量之和"：配额切的是池子的**容量**，
        不是当前消耗。拿 used_gpu 比会让「总量 100、已用 20」的池只能再分 20 卡，
        剩下 60 卡永远分不出去。
        """
        allocated_gpu, allocated_cpu = await self._uow.pool_quotas.limit_sum(
            pool.id, exclude_id=exclude_id
        )
        if allocated_gpu + gpu_limit > pool.total_gpu:
            raise ConflictError(
                f"配额总和超过资源池 GPU 容量：已分配 {allocated_gpu} 卡，"
                f"池总量 {pool.total_gpu} 卡"
            )
        if allocated_cpu + cpu_limit > pool.total_cpu:
            raise ConflictError(
                f"配额总和超过资源池 CPU 容量：已分配 {allocated_cpu} 核，"
                f"池总量 {pool.total_cpu} 核"
            )

    async def _quota_outs(self, quotas: list[PoolQuota]) -> list[QuotaOut]:
        """批量组装出参：池名、客户名、已用量与剩余量。

        一次性把涉及的池、客户、整池占用查齐，避免按行 N+1：
        配额页默认一屏 20 行，逐行查会打出 60 条 SQL。
        """
        if not quotas:
            return []
        pool_ids = {quota.pool_id for quota in quotas}
        customer_ids = {quota.customer_id for quota in quotas}
        pools = {
            pool.id: pool for pool in await self._uow.pools.list_all(filters={"id": list(pool_ids)})
        }
        customers = {
            user.id: user
            for user in await self._uow.users.list_all(filters={"id": list(customer_ids)})
        }
        # 每个池一条聚合查询，通常只有 1~3 个池
        used_by_pool = {
            pool_id: await self._uow.pool_quotas.used_by_pool(pool_id) for pool_id in pool_ids
        }
        result: list[QuotaOut] = []
        for quota in quotas:
            used_gpu, used_cpu = used_by_pool.get(quota.pool_id, {}).get(quota.customer_id, (0, 0))
            pool = pools.get(quota.pool_id)
            customer = customers.get(quota.customer_id)
            result.append(
                QuotaOut(
                    id=quota.id,
                    pool_id=quota.pool_id,
                    pool_name=pool.pool_name if pool else f"池 {quota.pool_id}",
                    customer_id=quota.customer_id,
                    customer_name=(
                        (customer.real_name or customer.username)
                        if customer
                        else f"客户 {quota.customer_id}"
                    ),
                    gpu_limit=quota.gpu_limit,
                    cpu_limit=quota.cpu_limit,
                    gpu_used=used_gpu,
                    cpu_used=used_cpu,
                    gpu_available=max(0, quota.gpu_limit - used_gpu),
                    cpu_available=max(0, quota.cpu_limit - used_cpu),
                    note=quota.note,
                    created_at=quota.created_at,
                    updated_at=quota.updated_at,
                )
            )
        return result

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
