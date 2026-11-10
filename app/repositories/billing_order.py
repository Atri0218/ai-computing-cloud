"""计费订单 Repository。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.sql import ColumnElement

from app.models.billing_order import BillingOrder
from app.models.compute_job import ComputeJob
from app.models.user import User
from app.repositories.base import BaseRepository


class BillingOrderRepository(BaseRepository[BillingOrder]):
    """订单数据访问：含金额聚合。"""

    model = BillingOrder
    keyword_fields = ("order_no",)

    def _keyword_extras(self, text: str) -> list[ColumnElement[bool]]:
        """账单/订单要能按客户名或任务号搜：表上只有两个 FK。

        IN 子查询而不是 JOIN，count 才不需要 distinct —— total 与当页条数必须同源。
        """
        customers = select(User.id).where(
            or_(
                self.keyword_like(User.username, text),
                self.keyword_like(User.real_name, text),
                self.keyword_like(User.phone, text),
            )
        )
        jobs = select(ComputeJob.id).where(self.keyword_like(ComputeJob.job_no, text))
        return [BillingOrder.customer_id.in_(customers), BillingOrder.job_id.in_(jobs)]

    async def get_job_prepay(self, job_id: int) -> BillingOrder | None:
        """取该任务的预付订单（``source=job_prepay`` 且仍在 ``paid``）。

        只认这一种来源，不是"该任务的第一张订单"：后台补录（manual）的账可能是另一笔
        线下服务，客户提前结束任务不该退那笔钱；``settled`` 也不认，已出财务账的订单
        金额整行锁死（见 ``BillingService.update_order``），退款会把对好的账改脏。
        """
        stmt = (
            select(BillingOrder)
            .where(
                BillingOrder.job_id == job_id,
                BillingOrder.source == "job_prepay",
                BillingOrder.status == "paid",
            )
            .order_by(BillingOrder.id)
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def list_by_job_id(self, job_id: int) -> list[BillingOrder]:
        """列出任务关联的全部订单，供售后 Agent 解释预付和退款依据。"""
        stmt = select(BillingOrder).where(BillingOrder.job_id == job_id).order_by(BillingOrder.id)
        return list(await self._session.scalars(stmt))

    async def sum_amount(
        self,
        *,
        customer_id: int | None = None,
        status: str | None = None,
        statuses: Sequence[str] | None = None,
        start: date | None = None,
        end: date | None = None,
        keyword: str | None = None,
    ) -> Decimal:
        """账单汇总：金额一律用 Decimal 聚合，绝不用 float 累加。

        statuses 用于"已付= paid+settled"这类多状态口径，
        避免调用方把同一语义拆成多次 sum。
        keyword 与列表同源：合计忽略关键字会让"搜了客户仍显示全平台金额"。
        """
        conditions = self._conditions({"customer_id": customer_id, "status": status}, keyword)
        if statuses:
            conditions.append(BillingOrder.status.in_(list(statuses)))
        if start:
            conditions.append(func.date(BillingOrder.created_at) >= start)
        if end:
            conditions.append(func.date(BillingOrder.created_at) <= end)
        stmt = select(func.sum(BillingOrder.total_amount)).select_from(BillingOrder)
        if conditions:
            stmt = stmt.where(*conditions)
        total = await self._session.scalar(stmt)
        return Decimal(total or 0)

    async def paginate_with_range(
        self,
        *,
        filters: dict[str, object] | None = None,
        keyword: str | None = None,
        start: date | None = None,
        end: date | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[BillingOrder], int]:
        """账期区间分页：在通用等值过滤之上叠加 created_at 的日期范围。"""
        conditions = self._conditions(filters or {}, keyword)
        if start:
            conditions.append(func.date(BillingOrder.created_at) >= start)
        if end:
            conditions.append(func.date(BillingOrder.created_at) <= end)

        total = await self._count_where(conditions)
        stmt = select(BillingOrder).where(*conditions).order_by(BillingOrder.id.desc())
        rows = await self._session.scalars(stmt.offset(offset).limit(limit))
        return list(rows), total

    async def summary_in_range(
        self,
        *,
        start: date,
        end_exclusive: date,
        customer_id: int | None = None,
    ) -> dict[str, object]:
        """月报工具的订单金额与数量聚合，金额仍使用 Decimal。"""
        conditions = [
            BillingOrder.created_at >= start,
            BillingOrder.created_at < end_exclusive,
        ]
        if customer_id is not None:
            conditions.append(BillingOrder.customer_id == customer_id)

        total = await self._session.scalar(
            select(func.sum(BillingOrder.total_amount)).where(*conditions)
        )
        count = await self._session.scalar(
            select(func.count()).select_from(BillingOrder).where(*conditions)
        )
        paid = await self._session.scalar(
            select(func.sum(BillingOrder.total_amount)).where(
                *conditions,
                BillingOrder.status.in_(("paid", "settled")),
            )
        )
        unpaid = await self._session.scalar(
            select(func.sum(BillingOrder.total_amount)).where(
                *conditions,
                BillingOrder.status == "unpaid",
            )
        )
        return {
            "total_amount": Decimal(total or 0),
            "paid_amount": Decimal(paid or 0),
            "unpaid_amount": Decimal(unpaid or 0),
            "order_count": int(count or 0),
        }

    async def list_capacity_forecast_rows(
        self,
        *,
        pool_id: int,
        start_at: datetime,
        end_at: datetime,
    ) -> list[dict[str, Any]]:
        """取容量预测所需的最小订单与任务字段。

        订单金额不能直接说明需要多少 GPU，因此通过 ``job_id`` 关联任务，读取申请卡数、
        时长和资源池。这里只返回最小字段，避免把完整账单明细送进 Agent 上下文。
        """
        stmt = (
            select(
                BillingOrder.id.label("order_id"),
                BillingOrder.created_at.label("demand_at"),
                BillingOrder.source.label("order_source"),
                BillingOrder.status.label("order_status"),
                BillingOrder.total_amount.label("order_amount"),
                ComputeJob.id.label("job_id"),
                ComputeJob.job_no,
                ComputeJob.gpu_num,
                ComputeJob.cpu_num,
                ComputeJob.start_time,
                ComputeJob.end_time,
                ComputeJob.time_limit_minutes,
                ComputeJob.status.label("job_status"),
            )
            .join(ComputeJob, BillingOrder.job_id == ComputeJob.id)
            .where(
                ComputeJob.pool_id == pool_id,
                BillingOrder.created_at >= start_at,
                BillingOrder.created_at < end_at,
            )
            .order_by(BillingOrder.created_at, BillingOrder.id)
        )
        result = await self._session.execute(stmt)
        return [dict(row._mapping) for row in result.all()]
