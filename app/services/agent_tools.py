"""供 MCP Server 调用的真实只读业务查询。"""

from __future__ import annotations

import calendar
from datetime import date
from decimal import Decimal
from typing import Any

from app.db.uow import UnitOfWork
from app.exceptions import BusinessValidationError, NotFoundError
from app.models.user import User


def month_bounds(month: str) -> tuple[date, date]:
    try:
        year_text, month_text = month.split("-", 1)
        year = int(year_text)
        month_no = int(month_text)
        start = date(year, month_no, 1)
    except (TypeError, ValueError) as exc:
        raise BusinessValidationError("月份必须是 YYYY-MM") from exc
    end = date(year + 1, 1, 1) if month_no == 12 else date(year, month_no + 1, 1)
    return start, end


def previous_month(today: date | None = None) -> str:
    current = today or date.today()
    year, month_no = current.year, current.month - 1
    if month_no == 0:
        year -= 1
        month_no = 12
    return f"{year:04d}-{month_no:02d}"


def _customer_scope(user: User) -> int | None:
    return user.id if user.role == "customer" else None


class AgentToolService:
    """MCP Server 的业务数据入口。

    这里不复用会暴露整页字段的普通接口，而是返回最小、稳定的工具结果；用户身份和数据
    作用域仍由当前登录用户决定。
    """

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def job_status(self, user: User, job_no: str) -> dict[str, Any]:
        job = await self._uow.jobs.get_by_job_no(job_no)
        if job is None:
            raise NotFoundError("任务")
        if _customer_scope(user) is not None and job.customer_id != user.id:
            raise NotFoundError("任务")
        return {
            "job_no": job.job_no,
            "job_type": job.job_type,
            "status": job.status,
            "pool_id": job.pool_id,
            "gpu_num": job.gpu_num,
            "cpu_num": job.cpu_num,
            "priority": job.priority,
            "time_limit_minutes": job.time_limit_minutes,
            "start_time": job.start_time.isoformat() if job.start_time else None,
            "end_time": job.end_time.isoformat() if job.end_time else None,
            "created_at": job.created_at.isoformat(),
            "customer_id": job.customer_id,
        }

    async def billing_summary(self, user: User, month: str) -> dict[str, Any]:
        start, end = month_bounds(month)
        result = await self._uow.billing_orders.summary_in_range(
            start=start,
            end_exclusive=end,
            customer_id=_customer_scope(user),
        )
        return {
            "month": month,
            **result,
            "currency": "元",
        }

    async def job_billing(self, user: User, job_no: str) -> dict[str, Any]:
        """按任务号查询关联订单，严格走当前客户的数据作用域。"""
        job = await self._uow.jobs.get_by_job_no(job_no)
        if job is None:
            raise NotFoundError("任务")
        if _customer_scope(user) is not None and job.customer_id != user.id:
            raise NotFoundError("任务")
        orders = await self._uow.billing_orders.list_by_job_id(job.id)
        return {
            "job_no": job.job_no,
            "job_status": job.status,
            "orders": [
                {
                    "order_no": order.order_no,
                    "billing_type": order.billing_type,
                    "total_amount": float(order.total_amount),
                    "status": order.status,
                    "source": order.source,
                    "created_at": order.created_at.isoformat(),
                }
                for order in orders
            ],
            "order_count": len(orders),
            "total_amount": float(sum((order.total_amount for order in orders), Decimal("0"))),
            "currency": "元",
        }

    async def job_type_breakdown(self, user: User, month: str) -> dict[str, Any]:
        start, end = month_bounds(month)
        counts = await self._uow.jobs.count_by_type_in_range(
            start,
            end,
            customer_id=_customer_scope(user),
        )
        total = sum(counts.values())
        items = [
            {
                "job_type": job_type,
                "count": count,
                "ratio": round(count / total, 4) if total else 0.0,
            }
            for job_type, count in sorted(counts.items())
        ]
        return {"month": month, "total": total, "items": items}

    async def pool_status(
        self,
        pool_code: str | None = None,
        pool_id: int | None = None,
    ) -> dict[str, Any]:
        pools = await self._uow.pools.list_all(
            filters={"id": pool_id, "pool_code": pool_code},
            order_by="id",
            limit=100,
        )
        return {
            "pools": [
                {
                    "pool_id": pool.id,
                    "pool_code": pool.pool_code,
                    "pool_name": pool.pool_name,
                    "pool_type": pool.pool_type,
                    "status": pool.status,
                    "total_gpu": pool.total_gpu,
                    "used_gpu": pool.used_gpu,
                    "available_gpu": max(0, pool.total_gpu - pool.used_gpu),
                    "total_cpu": pool.total_cpu,
                    "used_cpu": pool.used_cpu,
                    "available_cpu": max(0, pool.total_cpu - pool.used_cpu),
                }
                for pool in pools
            ],
            "count": len(pools),
        }

    async def alert_summary(self, user: User, month: str) -> dict[str, Any]:
        if user.role == "customer":
            raise NotFoundError("告警")
        start, end = month_bounds(month)
        result = await self._uow.alerts.summary_in_range(start, end)
        return {"month": month, **result}

    async def monthly_report_facts(self, user: User, month: str) -> dict[str, Any]:
        """一次返回月报所需事实，FlanGraph 仍按节点逐步调用。"""
        start, _ = month_bounds(month)
        if user.role not in {"admin", "operator"}:
            raise BusinessValidationError("月度运营报告仅向管理员和运维开放")
        month_days = calendar.monthrange(start.year, start.month)[1]
        return {
            "month": month,
            "month_days": month_days,
            "billing": await self.billing_summary(user, month),
            "job_types": await self.job_type_breakdown(user, month),
            "alerts": await self.alert_summary(user, month),
        }

    @staticmethod
    def serialize_decimal(value: object) -> object:
        return float(value) if isinstance(value, Decimal) else value
