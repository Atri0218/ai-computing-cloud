"""供 MCP Server 调用的真实业务查询。"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from app.core.config import settings
from app.db.uow import UnitOfWork
from app.exceptions import BusinessValidationError, NotFoundError, PermissionDeniedError
from app.models.user import User
from app.services.capacity_forecast import CapacityForecastService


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
            "queue_hold": job.queue_hold,
            "queue_hold_reason": job.queue_hold_reason,
            "queued_at": job.queued_at.isoformat() if job.queued_at else None,
            "accumulated_run_seconds": job.accumulated_run_seconds,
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

    async def capacity_forecast(
        self,
        user: User,
        *,
        pool_id: int,
        history_days: int = 30,
        horizon_days: int = 7,
    ) -> dict[str, Any]:
        return await CapacityForecastService(self._uow).forecast(
            user,
            pool_id=pool_id,
            history_days=history_days,
            horizon_days=horizon_days,
        )

    async def energy_summary(self, user: User, *, days: int = 30) -> dict[str, Any]:
        """返回全数据中心能效摘要。

        现有 `t_energy_metric` 是全中心日指标，没有 pool_id，不能把 PUE 归属到某个
        资源池。工具会明确返回这个限制，避免模型把池利用率与 PUE 强行绑定。
        """
        if user.role not in {"admin", "operator"}:
            raise PermissionDeniedError("只有管理员或运维可以查看能效数据")
        end = date.today()
        start = end - timedelta(days=days - 1)
        metrics = await self._uow.energy_metrics.list_by_range(start, end)
        if not metrics:
            return {
                "available": False,
                "days": days,
                "scope": "data_center",
                "message": "分析窗口内没有能效数据",
                "limitation": "能效数据缺失，无法评估 PUE 或能耗趋势。",
            }
        avg_pue = sum((metric.pue for metric in metrics), Decimal("0")) / len(metrics)
        total_energy = sum((metric.total_energy for metric in metrics), Decimal("0"))
        carbon = sum((metric.carbon_emission for metric in metrics), Decimal("0"))
        latest = metrics[-1]
        return {
            "available": True,
            "days": days,
            "scope": "data_center",
            "start_date": metrics[0].record_date.isoformat(),
            "end_date": latest.record_date.isoformat(),
            "latest_pue": float(latest.pue),
            "average_pue": float(avg_pue.quantize(Decimal("0.0001"))),
            "min_pue": float(min(metric.pue for metric in metrics)),
            "max_pue": float(max(metric.pue for metric in metrics)),
            "total_energy_kwh": float(total_energy.quantize(Decimal("0.01"))),
            "carbon_emission_kg": float(carbon.quantize(Decimal("0.01"))),
            "trend": [
                {
                    "date": metric.record_date.isoformat(),
                    "pue": float(metric.pue),
                    "total_energy_kwh": float(metric.total_energy),
                }
                for metric in metrics
            ],
            "limitation": (
                "能效指标为全数据中心口径，未按资源池拆分，不能把单池利用率直接归因到 PUE。"
            ),
        }

    async def alert_summary(self, user: User, month: str) -> dict[str, Any]:
        if user.role == "customer":
            raise NotFoundError("告警")
        start, end = month_bounds(month)
        result = await self._uow.alerts.summary_in_range(start, end)
        return {"month": month, **result}

    async def alert_reports(
        self,
        user: User,
        *,
        status: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """待分诊报障的最小工具视图，客户只能看到自己的工单。"""
        rows = await self._uow.alert_reports.list_all(
            filters={
                "customer_id": _customer_scope(user),
                "status": status,
            },
            order_by="-id",
            limit=limit,
        )
        jobs = await self._uow.jobs.list_by_ids(sorted({row.job_id for row in rows}))
        job_nos = {job.id: job.job_no for job in jobs}
        return {
            "count": len(rows),
            "items": [
                {
                    "report_id": row.id,
                    "job_id": row.job_id,
                    "job_no": job_nos.get(row.job_id),
                    "customer_id": row.customer_id,
                    "content": row.content,
                    "status": row.status,
                    "device_id": row.device_id,
                    "alert_id": row.alert_id,
                    "handle_note": row.handle_note,
                    "created_at": row.created_at.isoformat(),
                }
                for row in rows
            ],
        }

    async def alerts(
        self,
        user: User,
        *,
        status: str | None = None,
        level: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        if user.role == "customer":
            raise NotFoundError("告警")
        rows = await self._uow.alerts.list_all(
            filters={"status": status, "level": level},
            order_by="-alert_time",
            limit=limit,
        )
        codes = await self._uow.devices.code_map(row.device_id for row in rows)
        return {
            "count": len(rows),
            "items": [
                {
                    "alert_id": row.id,
                    "device_id": row.device_id,
                    "device_code": codes.get(row.device_id),
                    "alert_type": row.alert_type,
                    "level": row.level,
                    "content": row.content,
                    "status": row.status,
                    "handler_id": row.handler_id,
                    "alert_time": row.alert_time.isoformat(),
                }
                for row in rows
            ],
        }

    async def alert_detail(self, user: User, alert_id: int) -> dict[str, Any]:
        if user.role == "customer":
            raise NotFoundError("告警")
        alert = await self._uow.alerts.get_or_raise(alert_id, "告警")
        codes = await self._uow.devices.code_map([alert.device_id])
        return {
            "alert_id": alert.id,
            "device_id": alert.device_id,
            "device_code": codes.get(alert.device_id),
            "alert_type": alert.alert_type,
            "level": alert.level,
            "content": alert.content,
            "status": alert.status,
            "handler_id": alert.handler_id,
            "alert_time": alert.alert_time.isoformat(),
        }

    async def device_detail(self, user: User, device_code: str) -> dict[str, Any]:
        """分诊需要设备内部 ID，但模型只应看到设备编码和最小运行字段。"""
        if user.role not in {"admin", "operator"}:
            raise NotFoundError("设备")
        rows = await self._uow.devices.list_all(
            filters={"device_code": device_code.strip().upper()},
            limit=1,
        )
        if not rows:
            raise NotFoundError("设备")
        device = rows[0]
        return {
            "device_id": device.id,
            "device_code": device.device_code,
            "device_type": device.device_type,
            "status": device.status,
            "model": device.model,
            "gpu_model": device.gpu_model,
            "cpu_cores": device.cpu_cores,
            "memory_gb": device.memory_gb,
        }

    async def diagnose_report_demo(self, user: User, job_no: str) -> dict[str, Any]:
        """生成明确标注的演示分诊诊断，不冒充真实监控或设备绑定。

        平台当前只记录任务所属资源池，没有任务到具体设备的绑定。课程演示模式从真实
        报障和任务出发，用稳定规则给出候选设备、告警类型和级别；管理员必须在确认
        弹窗中审阅，确认后才会写入真实告警记录。
        """
        if not settings.agent_triage_demo_mode:
            raise BusinessValidationError("模拟分诊诊断未启用")
        if user.role not in {"admin", "operator"}:
            raise PermissionDeniedError("只有管理员或运维可以使用演示分诊")
        job = await self._uow.jobs.get_by_job_no(job_no)
        if job is None:
            raise NotFoundError("任务")
        report = await self._uow.alert_reports.find_pending(job.id)
        if report is None:
            raise NotFoundError("待分诊报障")
        devices = await self._uow.devices.list_all(
            filters={"device_type": "gpu", "status": "running"},
            order_by="device_code",
            limit=20,
        )
        if not devices:
            devices = await self._uow.devices.list_all(
                filters={"device_type": "gpu"},
                order_by="device_code",
                limit=20,
            )
        if not devices:
            raise NotFoundError("可模拟的 GPU 设备")
        device = next(
            (item for item in devices if item.device_code.upper() == "GPU-A02"),
            devices[0],
        )
        content = report.content
        if any(word in content for word in ("温度", "过温", "高温")):
            alert_type, level = "temp", "critical"
            note = f"演示诊断：{device.device_code} 疑似温度异常，请结合真实温度曲线复核"
        elif any(word in content for word in ("网络", "丢包", "延迟")):
            alert_type, level = "network", "warning"
            note = f"演示诊断：{device.device_code} 疑似网络异常，请结合交换机日志复核"
        elif any(word in content for word in ("离线", "宕机", "失联")):
            alert_type, level = "offline", "critical"
            note = f"演示诊断：{device.device_code} 疑似离线，请结合带外管理核实"
        else:
            alert_type, level = "load", "warning"
            note = f"演示诊断：任务输出异常，候选设备 {device.device_code}，建议核验计算单元和负载"
        return {
            "simulation": True,
            "report_id": report.id,
            "job_no": job.job_no,
            "pool_id": job.pool_id,
            "device_id": device.id,
            "device_code": device.device_code,
            "alert_type": alert_type,
            "level": level,
            "note": note,
            "disclaimer": (
                "该设备为演示候选，不是平台实时监控结论；平台没有任务-设备绑定记录。"
                "管理员确认前，不会生成正式告警。"
            ),
        }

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
