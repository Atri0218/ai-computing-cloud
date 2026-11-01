"""看板客户视角隔离的单测（不依赖 MySQL）。

看板是唯一"聚合整表、不判归属"的读接口，而 dashboard:view 同时授给了客户角色
（客户登录后要有首页），所以它的隔离必须在 Service 层做。这里用假 UoW 断言两件事：
1. 客户视角确实把 customer_id 下推到了任务聚合；
2. 客户视角连平台侧仓储一次都没碰——比"返回值为空"更强，
   将来有人加一张新卡片也不会悄悄把全平台数据带回响应里。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.services.dashboard import TREND_DAYS, DashboardService

# 能耗读数的日期只用来拼 pue_trend 的字典值，测试不校验它，给个固定值即可
end_of_window = date.today()


class _Calls:
    def __init__(self) -> None:
        self.jobs: list[dict[str, object]] = []
        self.platform: list[str] = []


class _Jobs:
    def __init__(self, calls: _Calls) -> None:
        self._calls = calls

    async def count_by_status(self, customer_id: int | None = None) -> dict[str, int]:
        self._calls.jobs.append({"method": "count_by_status", "customer_id": customer_id})
        return {"running": 1} if customer_id is not None else {"running": 7, "queued": 3}

    async def count_finished_daily(
        self, start: date, end: date, customer_id: int | None = None
    ) -> list[tuple[str, int]]:
        self._calls.jobs.append({"method": "count_finished_daily", "customer_id": customer_id})
        return [(end.isoformat(), 2 if customer_id is not None else 9)]


class _Platform:
    """任何一次访问都记进 calls.platform，用来断言客户视角根本没查过。"""

    def __init__(self, calls: _Calls, name: str) -> None:
        self._calls = calls
        self._name = name

    async def _hit(self, **kwargs) -> object:
        self._calls.platform.append(self._name)
        if self._name == "devices":
            return {"fault": 1, "idle": 4}
        if self._name == "pools":
            return [
                SimpleNamespace(
                    id=1,
                    pool_name="GPU 训练池 A",
                    total_gpu=64,
                    used_gpu=31,
                    total_cpu=1024,
                    used_cpu=216,
                )
            ]
        if self._name == "alerts":
            return 5
        return [
            SimpleNamespace(
                record_date=end_of_window,
                pue=Decimal("1.18"),
                total_energy=Decimal("1000.00"),
            )
        ]

    def __getattr__(self, item):  # count_by_status / list_all / count_open / list_by_range ...
        async def _call(*args, **kwargs):
            return await self._hit(**kwargs)

        return _call


class _Uow:
    def __init__(self) -> None:
        self.calls = _Calls()
        self.jobs = _Jobs(self.calls)
        self.devices = _Platform(self.calls, "devices")
        self.pools = _Platform(self.calls, "pools")
        self.alerts = _Platform(self.calls, "alerts")
        self.energy_metrics = _Platform(self.calls, "energy_metrics")


async def test_customer_view_only_reads_own_job_aggregates() -> None:
    uow = _Uow()
    out = await DashboardService(uow).overview(customer_id=10)

    assert [c["customer_id"] for c in uow.calls.jobs] == [10, 10], "两个任务聚合都必须带客户口径"
    assert uow.calls.platform == [], f"客户视角不应触碰平台侧仓储，实际碰了：{uow.calls.platform}"
    assert out["job_status"] == {"running": 1}
    # 平台侧字段保留键名（前端共用同一份结构），但值必须是空态而不是 0 以外的占位
    assert out["device_status"] == {}
    assert out["alert_by_level"] == {}
    assert out["pool_utilization"] == []
    assert out["pue_trend"] == []
    assert out["alert_open_count"] == 0
    assert out["total_gpu_used"] == 0
    assert out["total_gpu_capacity"] == 0
    assert out["latest_pue"] == Decimal("0")


async def test_customer_view_keeps_full_zero_filled_throughput_axis() -> None:
    """补零逻辑对客户同样生效：轴不能因为某天没完成任务就塌成一段。"""
    out = await DashboardService(_Uow()).overview(customer_id=10)
    assert len(out["job_throughput"]) == TREND_DAYS
    assert sum(item["finished"] for item in out["job_throughput"]) == 2


@pytest.mark.parametrize("customer_id", [None])
async def test_platform_view_is_unscoped(customer_id: int | None) -> None:
    uow = _Uow()
    out = await DashboardService(uow).overview(customer_id=customer_id)

    assert [c["customer_id"] for c in uow.calls.jobs] == [None, None]
    assert set(uow.calls.platform) == {"devices", "pools", "alerts", "energy_metrics"}
    assert out["device_status"] == {"fault": 1, "idle": 4}
    assert out["job_status"] == {"running": 7, "queued": 3}
    assert out["alert_open_count"] == 5
    assert out["total_gpu_capacity"] == 64
    assert out["pool_utilization"][0]["gpu_usage_rate"] == pytest.approx(48.44)
    assert out["latest_pue"] == Decimal("1.18")
