"""订单驱动容量预测的确定性行为测试。"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from app.agents.tool_specs import TOOL_ALLOWLISTS, TOOL_SPECS
from app.main import create_app
from app.services.capacity_forecast import build_capacity_forecast


def _rows(*, base_gpu: int, step: float, days: int = 30) -> list[dict[str, object]]:
    end_date = date(2026, 11, 10)
    rows: list[dict[str, object]] = []
    for index in range(days):
        target_day = end_date - timedelta(days=days - index)
        start = datetime.combine(target_day, time(hour=9))
        end = start + timedelta(hours=6)
        gpu_num = round(base_gpu + index * step)
        rows.append(
            {
                "order_id": index + 1,
                "demand_at": start - timedelta(minutes=20),
                "order_source": "manual",
                "order_status": "settled",
                "order_amount": Decimal("100.00"),
                "job_id": index + 101,
                "job_no": f"FCST{index:04d}",
                "gpu_num": gpu_num,
                "cpu_num": gpu_num * 8,
                "start_time": start,
                "end_time": end,
                "time_limit_minutes": 360,
                "job_status": "succeeded",
            }
        )
    return rows


def test_order_driven_forecast_builds_daily_series_and_growth() -> None:
    forecast = build_capacity_forecast(
        _rows(base_gpu=15, step=0.6),
        pool_id=14,
        history_days=30,
        horizon_days=7,
        as_of=date(2026, 11, 10),
    )

    assert len(forecast["daily_series"]) == 30
    assert forecast["order_count"] == 30
    assert forecast["weekly_growth_rate"] > 0
    assert forecast["forecast_peak_gpu"] > 32
    assert forecast["simulation"] is True
    assert forecast["data_quality"] == "demo"
    assert forecast["confidence"] == "low"
    assert forecast["disclaimer"].startswith("当前预测主要基于演示订单")


def test_sparse_forecast_exposes_insufficient_data_instead_of_inventing() -> None:
    forecast = build_capacity_forecast(
        [],
        pool_id=15,
        history_days=30,
        horizon_days=7,
        as_of=date(2026, 11, 10),
    )

    assert forecast["order_count"] == 0
    assert forecast["forecast_peak_gpu"] == 0
    assert forecast["confidence"] == "low"
    assert forecast["data_quality"] == "measured"


def test_capacity_forecast_is_exposed_as_mcp_tool_and_route() -> None:
    spec = TOOL_SPECS["forecast_capacity_demand"]

    assert spec.source == "mcp"
    assert "forecast_capacity_demand" in TOOL_ALLOWLISTS["capacity_action"]
    assert "/api/v1/agent-tools/capacity/forecast" in create_app().openapi()["paths"]
