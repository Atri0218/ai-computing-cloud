"""订单驱动的容量需求预测。

预测计算保持在确定性业务工具中，不交给大模型心算。模型只负责选择工具、解释结果，
并根据预测与当前资源池容量决定是否创建扩容申请。
"""

from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from statistics import mean
from typing import Any

from app.db.uow import UnitOfWork
from app.exceptions import NotFoundError, PermissionDeniedError
from app.models.user import User


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _p90(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(len(ordered) * 0.9) - 1))]


def _duration_hours(row: dict[str, Any]) -> float:
    start = row.get("start_time")
    end = row.get("end_time")
    if isinstance(start, datetime) and isinstance(end, datetime) and end > start:
        return _clamp((end - start).total_seconds() / 3600, 0.25, 24.0)
    minutes = row.get("time_limit_minutes")
    if isinstance(minutes, int) and minutes > 0:
        return _clamp(minutes / 60, 0.25, 24.0)
    return 1.0


def _daily_peaks(
    intervals: list[tuple[datetime, datetime, int]],
    days: list[date],
) -> list[int]:
    peaks: list[int] = []
    for day in days:
        day_start = datetime.combine(day, time.min)
        day_end = day_start + timedelta(days=1)
        events: list[tuple[datetime, int]] = []
        for start, end, gpu_num in intervals:
            clipped_start = max(start, day_start)
            clipped_end = min(end, day_end)
            if clipped_end <= clipped_start:
                continue
            events.append((clipped_start, gpu_num))
            events.append((clipped_end, -gpu_num))
        active = 0
        peak = 0
        # 同一时刻先处理结束、再处理开始，避免把首尾相接的任务误判为并发。
        for _, delta in sorted(events, key=lambda item: (item[0], item[1])):
            active += delta
            peak = max(peak, active)
        peaks.append(peak)
    return peaks


def build_capacity_forecast(
    rows: list[dict[str, Any]],
    *,
    pool_id: int,
    history_days: int,
    horizon_days: int,
    as_of: date | None = None,
) -> dict[str, Any]:
    """从订单关联任务构造可解释的容量预测结果。"""
    end_date = as_of or date.today()
    start_date = end_date - timedelta(days=history_days)
    days = [start_date + timedelta(days=index) for index in range(history_days)]
    day_index = {day: index for index, day in enumerate(days)}
    daily_order_count = [0] * history_days
    daily_gpu_hours = [0.0] * history_days
    intervals: list[tuple[datetime, datetime, int]] = []
    seen_jobs: set[int] = set()
    manual_orders = 0
    total_amount = Decimal("0")

    for row in rows:
        demand_at = row.get("demand_at")
        if not isinstance(demand_at, datetime):
            continue
        demand_day = demand_at.date()
        if demand_day in day_index:
            daily_order_count[day_index[demand_day]] += 1
        if row.get("order_source") == "manual":
            manual_orders += 1
        amount = row.get("order_amount")
        if isinstance(amount, Decimal):
            total_amount += amount

        job_id = int(row.get("job_id") or 0)
        if job_id in seen_jobs:
            continue
        seen_jobs = seen_jobs | {job_id}
        gpu_num = max(0, int(row.get("gpu_num") or 0))
        if gpu_num == 0:
            continue
        start = row.get("start_time")
        interval_start = start if isinstance(start, datetime) else demand_at
        end = row.get("end_time")
        interval_end = (
            end
            if isinstance(end, datetime) and end > interval_start
            else interval_start + timedelta(hours=_duration_hours(row))
        )
        intervals.append((interval_start, interval_end, gpu_num))
        for day in days:
            day_start = datetime.combine(day, time.min)
            day_end = day_start + timedelta(days=1)
            overlap_start = max(interval_start, day_start)
            overlap_end = min(interval_end, day_end)
            if overlap_end > overlap_start:
                daily_gpu_hours[day_index[day]] += (
                    gpu_num * (overlap_end - overlap_start).total_seconds() / 3600
                )

    daily_peak = _daily_peaks(intervals, days)
    sample_days = sum(1 for count in daily_order_count if count)
    recent_size = min(7, max(3, history_days // 4))
    recent_peaks = daily_peak[-recent_size:]
    previous_peaks = daily_peak[-2 * recent_size : -recent_size]
    recent_average = mean(recent_peaks) if recent_peaks else 0.0
    previous_average = mean(previous_peaks) if previous_peaks else 0.0
    growth_rate = _clamp(
        (recent_average - previous_average) / max(previous_average, 1.0),
        -0.3,
        0.5,
    )
    history_average = mean(daily_peak) if daily_peak else 0.0
    baseline = max(recent_average, _p90(daily_peak), history_average)
    forecast_peak = math.ceil(baseline * (1 + max(0.0, growth_rate)) * 1.1)
    average_gpu_hours = mean(daily_gpu_hours) if daily_gpu_hours else 0.0
    forecast_gpu_hours = round(
        average_gpu_hours * (1 + max(0.0, growth_rate)) * horizon_days,
        2,
    )
    order_count = sum(daily_order_count)
    manual_ratio = manual_orders / order_count if order_count else 0.0
    confidence_score = 1.0
    if sample_days < 14:
        confidence_score -= 0.3
    if order_count < 20:
        confidence_score -= 0.2
    if manual_ratio >= 0.8:
        confidence_score -= 0.55
    if order_count == 0:
        confidence_score = 0.05
    confidence_score = round(_clamp(confidence_score, 0.05, 1.0), 2)
    confidence = (
        "high" if confidence_score >= 0.75 else "medium" if confidence_score >= 0.5 else "low"
    )
    simulation = manual_ratio >= 0.8

    forecast_order_count = round(
        (order_count / history_days if history_days else 0)
        * (1 + max(0.0, growth_rate))
        * horizon_days
    )
    return {
        "pool_id": pool_id,
        "simulation": simulation,
        "data_quality": "demo" if simulation else "measured",
        "confidence": confidence,
        "confidence_score": confidence_score,
        "history_days": history_days,
        "horizon_days": horizon_days,
        "window_start": start_date.isoformat(),
        "window_end": (end_date - timedelta(days=1)).isoformat(),
        "sample_days": sample_days,
        "order_count": order_count,
        "job_count": len(seen_jobs),
        "manual_order_ratio": round(manual_ratio, 4),
        "order_amount": float(total_amount),
        "gpu_hours": round(sum(daily_gpu_hours), 2),
        "historical_average_peak_gpu": round(history_average, 2),
        "recent_average_peak_gpu": round(recent_average, 2),
        "previous_average_peak_gpu": round(previous_average, 2),
        "weekly_growth_rate": round(growth_rate, 4),
        "forecast_peak_gpu": forecast_peak,
        "forecast_gpu_hours": forecast_gpu_hours,
        "forecast_order_count": forecast_order_count,
        "daily_series": [
            {
                "date": day.isoformat(),
                "order_count": daily_order_count[index],
                "gpu_hours": round(daily_gpu_hours[index], 2),
                "peak_gpu": daily_peak[index],
            }
            for index, day in enumerate(days)
        ],
        "method": "recent_weighted_peak_p90_with_10pct_safety_buffer",
        "assumptions": [
            "订单通过 job_id 关联任务，使用任务申请 GPU 数作为需求代理",
            "使用实际运行时长；缺失时使用任务时长上限",
            "未来需求延续最近一个月的短期趋势",
            "预测峰值包含 10% 安全缓冲",
        ],
        "limitations": [
            "短期统计不能识别突发营销活动、硬件故障或大客户临时签约",
            "演示订单不能作为真实采购和财务承诺",
        ],
        "disclaimer": (
            "当前预测主要基于演示订单，仅用于验证容量规划流程，不代表生产需求。"
            if simulation
            else "预测仅用于容量规划参考，最终扩容由管理员确认。"
        ),
    }


class CapacityForecastService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def forecast(
        self,
        user: User,
        *,
        pool_id: int,
        history_days: int = 30,
        horizon_days: int = 7,
    ) -> dict[str, Any]:
        if user.role not in {"admin", "operator"}:
            raise PermissionDeniedError("只有管理员或运维可以查看容量预测")
        pool = await self._uow.pools.get(pool_id)
        if pool is None:
            raise NotFoundError("资源池", pool_id)
        end_date = date.today()
        start_date = end_date - timedelta(days=history_days)
        rows = await self._uow.billing_orders.list_capacity_forecast_rows(
            pool_id=pool_id,
            start_at=datetime.combine(start_date, time.min),
            end_at=datetime.combine(end_date, time.min),
        )
        result = build_capacity_forecast(
            rows,
            pool_id=pool_id,
            history_days=history_days,
            horizon_days=horizon_days,
            as_of=end_date,
        )
        result.update(
            {
                "pool_code": pool.pool_code,
                "pool_name": pool.pool_name,
                "current_total_gpu": pool.total_gpu,
                "current_used_gpu": pool.used_gpu,
                "current_available_gpu": max(0, pool.total_gpu - pool.used_gpu),
            }
        )
        if not rows:
            result["insufficient_data"] = True
            result["recommendation"] = "insufficient_data"
            result["disclaimer"] = (
                "该资源池在分析窗口内没有订单数据，不能据此预测扩容，请先导入历史订单。"
            )
        else:
            result["insufficient_data"] = False
            result["capacity_gap"] = max(0, result["forecast_peak_gpu"] - pool.total_gpu)
            result["recommendation"] = "expand" if result["capacity_gap"] > 0 else "sufficient"
        return result
