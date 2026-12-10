"""算力任务服务：提交、调度队列、状态流转。"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import BusinessValidationError, ConflictError
from app.models.compute_job import ComputeJob
from app.models.resource_pool import ResourcePool
from app.schemas.common import Page
from app.schemas.job import (
    CANCELABLE_STATUSES,
    FINAL_STATUSES,
    ComputeJobOut,
    JobHoldIn,
    JobMigrateIn,
    JobQueueItem,
    JobStatusUpdate,
    JobSubmitIn,
    JobSubmitOut,
    JobSweepReport,
)
from app.services.user import ensure_customer
from app.services.wallet import prepay_job_order, refund_unused_balance

settings = get_settings()
logger = get_logger("job")

# 单轮扫描最多处理这么多条：留有余量即可，扫不完的下一次 tick 接着做，
# 这样一次异常/超时不会把整张任务表卷进同一个事务。
SWEEP_BATCH = 200


def generate_job_no() -> str:
    """任务编号：JOB + 日期 + 6 位随机后缀。

    为什么不用数据库自增：编号会出现在客户账单里，要求不可枚举、不可猜测。
    前缀与日期取自设计文档 3.3.1 的示例（JOB20260930001）；后缀从示例的 3 位加到 6 位，
    因为 3 位只有 4096 个取值，同一天提交到几十条就会撞唯一键（生日悖论，实测在测试库里复现）。
    """
    return f"JOB{datetime.now():%Y%m%d}{uuid.uuid4().hex[:6].upper()}"


class ComputeJobService:
    """任务调度业务编排。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def submit(self, payload: JobSubmitIn) -> JobSubmitOut:
        """提交任务：校验客户 -> 选池（未指定则由调度侧挑一个满足余量的池）->
        行锁扣减资源 -> 落任务（预占，防超卖）-> 出单并从客户余额预付 -> 自动起调。

        状态设计：``auto_schedule`` 打开（默认）时，余量校验一过就直接置 running 并写
        start_time，客户不再需要管理员在队列页手动"置为运行中"；关掉时退回 queued，
        由 ``PATCH /jobs/{id}/status`` 或 ``POST /jobs/scheduler/run`` 推进。
        两种口径下资源占用都在这一行预占，起调只是"开始使用"，不重复扣减。

        计费口径跟着时长上限走：预估 0 小时也要按默认时长收钱，否则任务跑满 60 分钟、
        账单却是 ¥0，与客户看到的"已分配算力"自相矛盾。管理员/调度员代客提交走同一条
        路径、同样扣该客户的余额——代客提交只是省掉客户自己点提交，不是免费用算力。
        """
        await ensure_customer(self._uow, payload.customer_id)

        pool_id = payload.pool_id
        if pool_id is None:
            # 设计文档 3.3.1：请求示例里没有 pool_id，响应里却有 —— 选池是调度侧职责
            candidate = await self._uow.pools.find_available(None, payload.gpu_num, payload.cpu_num)
            if candidate is None:
                raise ConflictError("没有满足余量要求的资源池，请联系运维扩容")
            pool_id = candidate.id
        # find_available 只读不加锁，扣减前必须重新按主键行锁，否则并发提交会超卖
        pool = await self._uow.pools.lock_for_update(pool_id)

        if pool.status != "active":
            raise ConflictError("资源池不可用，无法提交任务")
        if pool.total_gpu - pool.used_gpu < payload.gpu_num:
            raise ConflictError("GPU 余量不足")
        if pool.total_cpu - pool.used_cpu < payload.cpu_num:
            raise ConflictError("CPU 余量不足")

        # 客户配额：池有余量不代表这个客户还有额度。没有配额记录 = 不限制
        # （老客户与演示数据不必先逐个配一遍），一旦配了就必须守住上限。
        # 已用量含 queued：排队任务在 submit 时已经预占了池余量，
        # 只算 running 的话，客户可以堆一批排队任务绕过上限。
        # 这条读与上面的 lock_for_update 在同一事务里；分配/调整配额也锁同一个池行，
        # 所以"读已用 + 判上限"不会被并发分配撕开。
        quota = await self._uow.pool_quotas.get_by_pair(pool_id, payload.customer_id)
        if quota is not None:
            used_gpu, used_cpu = await self._uow.pool_quotas.used_by_customer(
                pool_id, payload.customer_id
            )
            if used_gpu + payload.gpu_num > quota.gpu_limit:
                raise ConflictError(
                    f"超出该客户在本池的 GPU 配额（已用 {used_gpu} / 上限 {quota.gpu_limit} 卡），"
                    "请调整配额或等待任务结单"
                )
            if used_cpu + payload.cpu_num > quota.cpu_limit:
                raise ConflictError(
                    f"超出该客户在本池的 CPU 配额（已用 {used_cpu} / 上限 {quota.cpu_limit} 核），"
                    "请调整配额或等待任务结单"
                )

        running = await self._uow.jobs.count_running_by_customer(payload.customer_id)
        if running >= settings.max_running_jobs_per_customer:
            raise BusinessValidationError(
                f"客户并行任务数已达上限({settings.max_running_jobs_per_customer})"
            )

        auto_start = settings.auto_schedule
        pool.used_gpu += payload.gpu_num
        pool.used_cpu += payload.cpu_num
        job = await self._uow.jobs.add(
            ComputeJob(
                job_no=generate_job_no(),
                pool_id=pool_id,
                job_type=payload.job_type,
                customer_id=payload.customer_id,
                gpu_num=payload.gpu_num,
                cpu_num=payload.cpu_num,
                priority=payload.priority,
                time_limit_minutes=payload.time_limit_minutes,
                status="running" if auto_start else "queued",
                start_time=datetime.now() if auto_start else None,
            )
        )
        # 预付：出单与扣款就在这个事务里完成。余额不足抛 409 时，上面刚插好的任务行
        # 与资源池预占一起回滚——"任务已经跑起来却没收钱"必须不可能发生。
        order, balance_after = await prepay_job_order(self._uow, job)
        # 提交点就在这里：此刻还持有资源池的 FOR UPDATE 行锁，
        # 越晚提交，其它并发提交等锁的时间越长（极端情况下撞 innodb_lock_wait_timeout 变 500）。
        await self._uow.commit()
        return JobSubmitOut(
            id=job.id,
            job_no=job.job_no,
            pool_id=job.pool_id,
            status=job.status,
            start_time=job.start_time,
            gpu_num=job.gpu_num,
            cpu_num=job.cpu_num,
            framework=payload.framework,
            estimated_hours=payload.estimated_hours,
            time_limit_minutes=job.time_limit_minutes,
            expected_end_time=job.expires_at(),
            order_no=order.order_no,
            paid_amount=order.total_amount,
            balance_after=balance_after,
        )

    async def list_jobs(
        self,
        pagination: PaginationParams,
        *,
        pool_id: int | None = None,
        customer_id: int | None = None,
        status: str | None = None,
        keyword: str | None = None,
    ) -> Page[ComputeJobOut]:
        items, total = await self._uow.jobs.paginate(
            filters={"pool_id": pool_id, "customer_id": customer_id, "status": status},
            keyword=keyword,
            offset=pagination.offset,
            limit=pagination.limit,
            order_by="-id",
        )
        return Page(
            items=[ComputeJobOut.model_validate(item) for item in items],
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    async def get_job(self, job_id: int) -> ComputeJobOut:
        job = await self._uow.jobs.get_or_raise(job_id, "任务")
        return ComputeJobOut.model_validate(job)

    async def queue(
        self,
        pool_id: int | None = None,
        customer_id: int | None = None,
        keyword: str | None = None,
    ) -> list[JobQueueItem]:
        """队列视图：排队中 + 运行中，按优先级（3 高优先）与提交顺序排列。"""
        jobs = await self._uow.jobs.list_queue(
            pool_id=pool_id, customer_id=customer_id, keyword=keyword
        )
        now = datetime.now()
        result: list[JobQueueItem] = []
        for job in jobs:
            deadline = job.expires_at()
            remain = None
            run_seconds = None
            if job.status == "running":
                if deadline is not None:
                    remain = max(0, int((deadline - now).total_seconds()))
                # 已运行只能从 start_time 起算。用 created_at 的话，"提交后等了 10 分钟
                # 才起调"和"提交完立刻起调"在页面上会显示成同一个数，倒计时也对不上。
                if job.start_time is not None:
                    run_seconds = max(0, int((now - job.start_time).total_seconds()))
            result.append(
                JobQueueItem(
                    id=job.id,
                    job_no=job.job_no,
                    pool_name=job.pool.pool_name,  # selectin 预加载，异步下不会触发隐式 IO
                    job_type=job.job_type,
                    priority=job.priority,
                    gpu_num=job.gpu_num,
                    cpu_num=job.cpu_num,
                    status=job.status,
                    queue_hold=job.queue_hold,
                    queue_hold_reason=job.queue_hold_reason,
                    queued_by=job.queued_by,
                    queued_at=job.queued_at,
                    accumulated_run_seconds=job.accumulated_run_seconds,
                    time_limit_minutes=job.time_limit_minutes,
                    wait_seconds=int((now - job.created_at).total_seconds()),
                    run_seconds=(job.accumulated_run_seconds if job.queue_hold else run_seconds),
                    remain_seconds=remain,
                )
            )
        return result

    async def sweep(self, now: datetime | None = None) -> JobSweepReport:
        """跑一轮调度：到期自动结单 + 排队自动起调，返回两条计数。

        为什么逐条加锁、逐条提交：一轮可能扫到几十条任务，整轮共用一个事务会把
        ``t_resource_pool`` 的行锁串成长事务，把客户的并发提交一起堵死；逐条提交
        还能让"第 3 条出错了"不至于回滚掉前 2 条已经确认的结单。

        ``now`` 是给测试与演示留的口子（传一个未来时刻即可模拟到期），
        生产路径不传，取当前时间。
        """
        moment = now or datetime.now()
        finished = 0
        for job_id, pool_id in await self._uow.jobs.list_running_for_sweep(SWEEP_BATCH):
            if await self._settle_if_expired(job_id, pool_id, moment):
                finished += 1
        started = 0
        for job_id in await self._uow.jobs.list_queued_ids(SWEEP_BATCH):
            if await self._dispatch(job_id, moment):
                started += 1
        return JobSweepReport(finished=finished, started=started)

    async def _settle_if_expired(self, job_id: int, pool_id: int, now: datetime) -> bool:
        """到期就把任务置 succeeded 并归还算力；未到期或状态已变则原样返回 False。

        加锁顺序必须和 ``submit`` 一致（先池、后任务）：反过来会和并发提交形成
        一对死锁。这里先锁池只是因为要拿到行锁的先后次序，真正的回退计算在锁内做。
        """
        try:
            pool = await self._uow.pools.lock_for_update(pool_id)
            job = await self._uow.jobs.lock_for_update(job_id)
            if job is None or job.status != "running":
                return False
            deadline = job.expires_at()
            if deadline is None or deadline > now:
                return False
            self._apply_release(pool, job.gpu_num, job.cpu_num)
            job.status = "succeeded"
            job.end_time = now
            return True
        finally:
            # 就算这轮什么都没改也要提交：否则 FOR UPDATE 的行锁会一直握到本轮扫完
            await self._uow.commit()

    async def _dispatch(self, job_id: int, now: datetime) -> bool:
        """起调排队中的任务：置 running 并写 start_time。

        这里刻意不再扣资源池占用——``submit`` 已经把这份算力预占了
        （``used_gpu/used_cpu`` 同时计排队与运行中的任务）。再扣一次会让池显示得
        比实际更满，新任务只能排队。客户配额是"上限"而不是预占，不参与这里的加减，
        已用量由 ``t_compute_job`` 实时聚合（见 PoolQuotaRepository）。
        """
        try:
            job = await self._uow.jobs.lock_for_update(job_id)
            if job is None or job.status != "queued" or job.queue_hold:
                return False
            job.status = "running"
            job.start_time = now
            return True
        finally:
            await self._uow.commit()

    async def update_status(self, job_id: int, payload: JobStatusUpdate) -> ComputeJobOut:
        """状态流转（调度器回调 / 运维手动干预）。

        规则：终态不可再变更；进入任何终态（succeeded / failed / canceled）都释放占用。
        释放口径必须和 submit 的预占一一对称——预占是从 queued 就开始算的，
        只给 failed/canceled 归还的话，每跑成功一个任务就永久漏掉一份配额，
        攒够之后资源池显示满、空闲设备却用不上，新任务只能排队。
        状态本身的合法性已由 ``JobStatusUpdate.status`` 的 Literal 在入参层拦下。
        """
        job = await self._uow.jobs.get_or_raise(job_id, "任务")
        if job.status in FINAL_STATUSES:
            raise ConflictError(f"任务已处于终态({job.status})，不能再次流转")
        if payload.status == "queued" and job.status != "queued":
            raise ConflictError("运行中任务不能直接改成排队，请使用“暂停调度”动作")
        if job.queue_hold and payload.status == "running":
            raise ConflictError("任务已暂停调度，请使用“恢复调度”动作")

        if payload.status in FINAL_STATUSES and (
            job.status == "running" or (job.status == "queued" and not job.queue_hold)
        ):
            await self._release(job.gpu_num, job.cpu_num, job.pool_id)

        job.status = payload.status
        if payload.status == "running" and job.start_time is None:
            job.start_time = datetime.now()
        if payload.status in FINAL_STATUSES and job.end_time is None:
            job.end_time = datetime.now()
        if payload.status in FINAL_STATUSES:
            job.queue_hold = False
            job.queue_hold_reason = None
            job.queued_by = None
            job.queued_at = None
        # 终态退差额：没跑完的那段预付金额退回余额。锁序仍是先池（_release 已加锁）后钱包，
        # 与 submit 保持一致；反着来会和并发提交凑成一对死锁。
        refund = Decimal("0")
        if payload.status in FINAL_STATUSES:
            refund = await refund_unused_balance(self._uow, job)
        await self._uow.commit()
        if refund > 0:
            logger.info("任务 %s 提前结束(%s)，退差额 ¥%s 回余额", job.job_no, job.status, refund)
        return ComputeJobOut.model_validate(job)

    async def hold(self, job_id: int, payload: JobHoldIn, *, user_id: int) -> ComputeJobOut:
        """暂停调度：释放当前占用，并让任务以 held queued 状态等待恢复。"""
        current = await self._uow.jobs.get_or_raise(job_id, "任务")
        if current.status not in {"queued", "running"}:
            raise ConflictError(f"当前状态({current.status})不可暂停调度")
        if current.queue_hold:
            raise ConflictError("任务已经处于暂停调度状态")
        pool = await self._uow.pools.lock_for_update(current.pool_id)
        job = await self._uow.jobs.lock_for_update(job_id)
        if job is None or job.status not in {"queued", "running"} or job.queue_hold:
            raise ConflictError("任务状态已变化，请刷新后重试")
        if job.status == "running" and job.start_time is not None:
            job.accumulated_run_seconds += max(
                0,
                int((datetime.now() - job.start_time).total_seconds()),
            )
        self._apply_release(pool, job.gpu_num, job.cpu_num)
        job.status = "queued"
        job.queue_hold = True
        job.queue_hold_reason = payload.reason
        job.queued_by = user_id
        job.queued_at = datetime.now()
        job.start_time = None
        job.end_time = None
        await self._uow.commit()
        return ComputeJobOut.model_validate(job)

    async def resume(self, job_id: int) -> ComputeJobOut:
        """恢复被暂停的任务：重新校验池余量并占用资源后进入 running。"""
        current = await self._uow.jobs.get_or_raise(job_id, "任务")
        if current.status != "queued" or not current.queue_hold:
            raise ConflictError("只有暂停调度的排队任务可以恢复")
        pool = await self._uow.pools.lock_for_update(current.pool_id)
        job = await self._uow.jobs.lock_for_update(job_id)
        if job is None or job.status != "queued" or not job.queue_hold:
            raise ConflictError("任务状态已变化，请刷新后重试")
        if pool.status != "active":
            raise ConflictError("资源池不可用，无法恢复任务")
        if pool.total_gpu - pool.used_gpu < job.gpu_num:
            raise ConflictError("GPU 余量不足，任务继续暂停排队")
        if pool.total_cpu - pool.used_cpu < job.cpu_num:
            raise ConflictError("CPU 余量不足，任务继续暂停排队")
        pool.used_gpu += job.gpu_num
        pool.used_cpu += job.cpu_num
        job.status = "running"
        job.queue_hold = False
        job.queue_hold_reason = None
        job.queued_by = None
        job.queued_at = None
        job.start_time = datetime.now()
        await self._uow.commit()
        return ComputeJobOut.model_validate(job)

    async def migrate(self, job_id: int, payload: JobMigrateIn) -> ComputeJobOut:
        """把暂停排队的任务迁移到另一个有余量的池，并在目标池恢复运行。"""
        current = await self._uow.jobs.get_or_raise(job_id, "任务")
        if current.status != "queued" or not current.queue_hold:
            raise ConflictError("只有暂停调度的排队任务可以迁移资源池")
        if payload.target_pool_id == current.pool_id:
            raise ConflictError("目标资源池与当前资源池相同")

        # 两个池必须按主键顺序加锁，避免并发迁移形成相反方向的死锁。
        pool_ids = sorted({current.pool_id, payload.target_pool_id})
        pools = {pool_id: await self._uow.pools.lock_for_update(pool_id) for pool_id in pool_ids}
        job = await self._uow.jobs.lock_for_update(job_id)
        if job is None or job.status != "queued" or not job.queue_hold:
            raise ConflictError("任务状态已变化，请刷新后重试")
        target = pools[payload.target_pool_id]
        if target.status != "active":
            raise ConflictError("目标资源池不可用")
        if target.total_gpu - target.used_gpu < job.gpu_num:
            raise ConflictError("目标资源池 GPU 余量不足")
        if target.total_cpu - target.used_cpu < job.cpu_num:
            raise ConflictError("目标资源池 CPU 余量不足")

        target.used_gpu += job.gpu_num
        target.used_cpu += job.cpu_num
        job.pool_id = target.id
        job.status = "running"
        job.queue_hold = False
        job.queue_hold_reason = None
        job.queued_by = None
        job.queued_at = None
        job.start_time = datetime.now()
        await self._uow.commit()
        return ComputeJobOut.model_validate(job)

    async def cancel(self, job_id: int) -> ComputeJobOut:
        """取消任务：仅排队中/运行中可取消。"""
        job = await self._uow.jobs.get_or_raise(job_id, "任务")
        if job.status not in CANCELABLE_STATUSES:
            raise ConflictError(f"当前状态({job.status})不可取消")
        return await self.update_status(job_id, JobStatusUpdate(status="canceled"))

    async def _release(self, gpu_num: int, cpu_num: int, pool_id: int) -> None:
        """释放资源占用：同样需要行锁，避免与提交操作产生竞态。"""
        pool = await self._uow.pools.lock_for_update(pool_id)
        self._apply_release(pool, gpu_num, cpu_num)

    @staticmethod
    def _apply_release(pool: ResourcePool, gpu_num: int, cpu_num: int) -> None:
        """占用回退，clamp 到 0。

        钳制而不是断言非负：``used_*`` 是任务预占的叠加计数，历史脏数据或人工改库
        都可能让某次归还超过它自己扣过的量。停在 0 只是少算，写成负数会把池余量
        算成大于总量的假数，选池与扩容判断都会跟着错。

        客户配额不在这里加减：配额是上限，已用量从任务表聚合，
        任务一进终态 SUM 自然下降，不需要第二份计数器。
        """
        pool.used_gpu = max(0, pool.used_gpu - gpu_num)
        pool.used_cpu = max(0, pool.used_cpu - cpu_num)
