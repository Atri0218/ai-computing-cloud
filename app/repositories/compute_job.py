"""算力任务 Repository。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, or_, select
from sqlalchemy.sql import ColumnElement

from app.models.compute_job import ComputeJob
from app.models.resource_pool import ResourcePool
from app.models.user import User
from app.repositories.base import BaseRepository

# 队列视图关注的状态：排队中与运行中
QUEUE_STATUSES = ("queued", "running")


class ComputeJobRepository(BaseRepository[ComputeJob]):
    """算力任务数据访问。"""

    model = ComputeJob
    keyword_fields = ("job_no",)

    def _keyword_extras(self, text: str) -> list[ColumnElement[bool]]:
        """让"按池名/客户名搜任务"也成立：这两个名字都不在任务表上。

        IN 子查询而不是 JOIN，count 才不需要 distinct —— total 与当页条数必须同源。
        """
        pools = select(ResourcePool.id).where(
            or_(
                self.keyword_like(ResourcePool.pool_code, text),
                self.keyword_like(ResourcePool.pool_name, text),
            )
        )
        customers = select(User.id).where(
            or_(self.keyword_like(User.username, text), self.keyword_like(User.real_name, text))
        )
        return [ComputeJob.pool_id.in_(pools), ComputeJob.customer_id.in_(customers)]

    async def list_by_ids(self, ids: list[int]) -> list[ComputeJob]:
        """批量按主键取任务。账单查询用它补齐任务编号与计费时长，避免 N+1。"""
        if not ids:
            return []
        stmt = select(ComputeJob).where(ComputeJob.id.in_(ids))
        return list(await self._session.scalars(stmt))

    async def get_by_job_no(self, job_no: str) -> ComputeJob | None:
        stmt = select(ComputeJob).where(ComputeJob.job_no == job_no.upper()).limit(1)
        return await self._session.scalar(stmt)

    async def count_by_type_in_range(
        self,
        start: date,
        end_exclusive: date,
        *,
        customer_id: int | None = None,
    ) -> dict[str, int]:
        """按任务类型统计区间内新建任务数，供月报 Agent 使用。"""
        conditions = [
            ComputeJob.created_at >= start,
            ComputeJob.created_at < end_exclusive,
        ]
        if customer_id is not None:
            conditions.append(ComputeJob.customer_id == customer_id)
        stmt = (
            select(ComputeJob.job_type, func.count())
            .where(*conditions)
            .group_by(ComputeJob.job_type)
        )
        rows = await self._session.execute(stmt)
        return {str(job_type): int(count) for job_type, count in rows.all()}

    async def list_queue(
        self,
        pool_id: int | None = None,
        customer_id: int | None = None,
        limit: int = 100,
        keyword: str | None = None,
    ) -> list[ComputeJob]:
        """队列视图：按优先级降序（3 高优先）+ 提交时间升序，符合调度器的 FIFO+优先级语义。"""
        return await self.list_all(
            filters={
                "pool_id": pool_id,
                "customer_id": customer_id,
                "status": list(QUEUE_STATUSES),
            },
            keyword=keyword,
            order_by="-priority,id",
            limit=limit,
        )

    async def list_running_for_sweep(self, limit: int) -> list[tuple[int, int]]:
        """扫描用：正在运行的 ``(任务 id, 资源池 id)``，按 id 升序保证处理顺序稳定。

        一起返回 pool_id 是为了让调度器能按"先锁池、再锁任务"的加锁顺序走
        （和 ``submit`` 一致），否则两个方向持锁会在 InnoDB 里形成死锁对。
        到期判断放在应用层做而不是写成 SQL：时长上限是"分钟数 + start_time"的复算，
        写成 MySQL 的 DATE_ADD 会让 SQLite 测试库跑不了同一条查询。
        """
        stmt = (
            select(ComputeJob.id, ComputeJob.pool_id)
            .where(ComputeJob.status == "running", ComputeJob.start_time.is_not(None))
            .order_by(ComputeJob.id)
            .limit(limit)
        )
        return [(int(row[0]), int(row[1])) for row in (await self._session.execute(stmt)).all()]

    async def list_queued_ids(self, limit: int) -> list[int]:
        """扫描用：排队中的任务 id，按优先级降序 + 提交顺序升序（高优先、先提交先起）。"""
        stmt = (
            select(ComputeJob.id)
            .where(ComputeJob.status == "queued", ComputeJob.queue_hold.is_(False))
            .order_by(ComputeJob.priority.desc(), ComputeJob.id)
            .limit(limit)
        )
        return list((await self._session.execute(stmt)).scalars())

    async def lock_for_update(self, job_id: int) -> ComputeJob | None:
        """行锁取任务：调度器必须用当前读，不能信任扫描阶段拿到的快照。

        为什么不用普通 select 再判断状态：InnoDB 在 REPEATABLE READ 下，事务里第一次
        普通读会固定快照，另一条事务随后提交的终态在快照里看不见——两个 worker 同时
        结单同一个任务就会各自释放一次算力，资源池的 used_gpu 直接扣重。
        FOR UPDATE 是当前读，配合锁内的状态复查，重复扫描自然收敛成空操作。
        """
        stmt = select(ComputeJob).where(ComputeJob.id == job_id).with_for_update()
        return await self._session.scalar(stmt)

    async def count_by_status(self, customer_id: int | None = None) -> dict[str, int]:
        """任务状态分布，用于看板吞吐统计。

        ``customer_id`` 非空时只统计该客户的任务：看板对客户角色也必须走这个口径，
        否则整表聚合会把别人的任务数一并下发（见 app/services/dashboard.py）。
        """
        stmt = select(ComputeJob.status, func.count()).group_by(ComputeJob.status)
        if customer_id is not None:
            stmt = stmt.where(ComputeJob.customer_id == customer_id)
        rows = await self._session.execute(stmt)
        return {status: int(count) for status, count in rows.all()}

    async def count_finished_daily(
        self, start: date, end: date, customer_id: int | None = None
    ) -> list[tuple[str, int]]:
        """按完成日聚合成功任务数 —— 运营看板的「任务吞吐」曲线（设计文档 5.2）。

        返回的日期用 ISO 字符串：MySQL 的 DATE() 结果经不同驱动可能落成 date 或 str，
        在数据层就归一化，Service 与看板拼轴时不必再判断类型。
        """
        day = func.date(ComputeJob.end_time)
        conditions = [
            ComputeJob.status == "succeeded",
            ComputeJob.end_time.is_not(None),
            day >= start,
            day <= end,
        ]
        if customer_id is not None:
            conditions.append(ComputeJob.customer_id == customer_id)
        stmt = select(day, func.count()).where(*conditions).group_by(day).order_by(day)
        rows = await self._session.execute(stmt)
        return [(str(row[0]), int(row[1])) for row in rows.all()]

    async def count_running_by_customer(self, customer_id: int) -> int:
        """客户并发任务数，用于配额限制。"""
        total = await self._session.scalar(
            select(func.count())
            .select_from(ComputeJob)
            .where(ComputeJob.customer_id == customer_id, ComputeJob.status.in_(QUEUE_STATUSES))
        )
        return int(total or 0)
