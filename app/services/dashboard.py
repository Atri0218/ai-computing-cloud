"""运营看板服务：跨模块聚合，只读不写。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import TypedDict

from app.db.uow import UnitOfWork

# 看板趋势窗口：与设计文档 3.3.2 的「近 30 日 PUE 趋势」口径保持一致
TREND_DAYS = 30


class DashboardOverview(TypedDict):
    """看板聚合结果。用 TypedDict 而非 Pydantic：结构固定且无需序列化校验。"""

    device_status: dict[str, int]
    job_status: dict[str, int]
    alert_open_count: int
    alert_by_level: dict[str, int]
    pool_utilization: list[dict[str, object]]
    latest_pue: Decimal
    total_gpu_used: int
    total_gpu_capacity: int
    pue_trend: list[dict[str, object]]
    job_throughput: list[dict[str, object]]


class DashboardService:
    """运营看板：算力利用率、任务吞吐、能效趋势。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def overview(self, customer_id: int | None = None) -> DashboardOverview:
        """首屏聚合。

        为什么不用 6 个独立接口：大屏首屏请求数越多，抖动越明显；
        服务端一次聚合可显著减少 RTT，且便于后续加缓存。

        ``customer_id`` 非空即"客户视角"：只算这个客户自己的任务口径，
        设备/资源池/告警/能耗等平台侧指标一律留空。
        必须分叉的原因：``dashboard:view`` 同时授给了客户与内部角色（客户登录后要有首页），
        而这些都是整表聚合、不判归属——不分叉就等于客户一登录就读走全平台的运营数据，
        权限码管"能不能进这个接口"，这里管"进来之后能看到哪些行"。
        """
        window_start = date.today() - timedelta(days=TREND_DAYS - 1)
        window_end = date.today()

        job_status = await self._uow.jobs.count_by_status(customer_id=customer_id)
        # 吞吐按天补零：否则没完成任务的日子在折线轴上直接消失，斜率会失真
        finished_by_day = dict(
            await self._uow.jobs.count_finished_daily(
                window_start, window_end, customer_id=customer_id
            )
        )
        job_throughput = [
            {
                "date": day,
                "finished": finished_by_day.get(day.isoformat(), 0),
            }
            for day in (window_start + timedelta(days=offset) for offset in range(TREND_DAYS))
        ]

        if customer_id is not None:
            return {
                "device_status": {},
                "job_status": job_status,
                "alert_open_count": 0,
                "alert_by_level": {},
                "pool_utilization": [],
                "latest_pue": Decimal("0"),
                "total_gpu_used": 0,
                "total_gpu_capacity": 0,
                "pue_trend": [],
                "job_throughput": job_throughput,
            }

        device_status = await self._uow.devices.count_by_status()
        pools = await self._uow.pools.list_all(order_by="id", limit=200)
        alerts = await self._uow.alerts.count_open()
        level_stats = await self._uow.alerts.count_by_level()

        total_gpu_capacity = sum(pool.total_gpu for pool in pools)
        total_gpu_used = sum(pool.used_gpu for pool in pools)
        pool_utilization = [
            {
                "pool_id": pool.id,
                "pool_name": pool.pool_name,
                "gpu_usage_rate": round(pool.used_gpu / pool.total_gpu * 100, 2)
                if pool.total_gpu
                else 0.0,
                "cpu_usage_rate": round(pool.used_cpu / pool.total_cpu * 100, 2)
                if pool.total_cpu
                else 0.0,
            }
            for pool in pools
        ]

        trends = await self._uow.energy_metrics.list_all(order_by="-record_date", limit=1)
        latest_pue = trends[0].pue if trends else Decimal("0")

        # 能效趋势：大屏要的是曲线而不是单点，所以按窗口取序列
        metrics = await self._uow.energy_metrics.list_by_range(window_start, window_end)
        pue_trend = [
            {
                "date": item.record_date,
                "pue": item.pue,
                "total_energy": item.total_energy,
            }
            for item in metrics
        ]

        return {
            "device_status": device_status,
            "job_status": job_status,
            "alert_open_count": alerts,
            "alert_by_level": level_stats,
            "pool_utilization": pool_utilization,
            "latest_pue": latest_pue,
            "total_gpu_used": total_gpu_used,
            "total_gpu_capacity": total_gpu_capacity,
            "pue_trend": pue_trend,
            "job_throughput": job_throughput,
        }
