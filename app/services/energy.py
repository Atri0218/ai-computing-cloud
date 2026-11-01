"""能效服务：能耗记录、PUE 查询、碳排核算。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from app.core.config import get_settings
from app.db.uow import UnitOfWork
from app.exceptions import BusinessValidationError
from app.models.energy_metric import EnergyMetric
from app.schemas.energy import (
    CarbonSummary,
    EnergyMetricCreate,
    EnergyMetricOut,
    PueSnapshot,
    PueTrendPoint,
)

settings = get_settings()


class EnergyService:
    """绿色能效业务。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def report(self, payload: EnergyMetricCreate) -> EnergyMetricOut:
        """能效数据上报（设计文档 3.2：POST /energy/report，采集器内部接口）。

        按日期 upsert：采集任务可能重复跑，重复上报应覆盖而不是报错。
        PUE / 碳排放缺省时在这里补齐 —— 口径唯一，避免每个采集端各算一套。
        """
        data = payload.model_dump()
        if data["pue"] is None:
            data["pue"] = (
                (data["total_energy"] / data["it_energy"]).quantize(Decimal("0.001"))
                if data["it_energy"]
                else Decimal("1")
            )
        if not data["carbon_emission"] and data["total_energy"]:
            data["carbon_emission"] = (
                data["total_energy"] * settings.carbon_emission_factor_kg_per_kwh
            ).quantize(Decimal("0.01"))

        existing = await self._uow.energy_metrics.get_by_date(payload.record_date)
        if existing is None:
            metric = await self._uow.energy_metrics.add(EnergyMetric(**data))
        else:
            for field, value in data.items():
                setattr(existing, field, value)
            await self._uow.commit()
            metric = existing
        return EnergyMetricOut.model_validate(metric)

    async def list_metrics(self, start: date, end: date) -> list[EnergyMetricOut]:
        """区间查询。越界参数交给 Pydantic/路由层，这里只做兜底防御。"""
        metrics = await self._uow.energy_metrics.list_by_range(start, end)
        return [EnergyMetricOut.model_validate(item) for item in metrics]

    async def pue_snapshot(self, target: date, trend_days: int = 30) -> PueSnapshot:
        """单日 PUE 指标 + 近 N 日趋势描述（设计文档 3.3.2）。"""
        metrics = await self._uow.energy_metrics.list_by_range(
            target - timedelta(days=trend_days - 1), target
        )
        current = next((item for item in metrics if item.record_date == target), None)
        if current is None:
            raise BusinessValidationError(f"{target} 无能效数据，请先上报")

        trend = ""
        if len(metrics) >= 2:
            first, last = metrics[0].pue, metrics[-1].pue
            trend = f"近 {len(metrics)} 日 PUE 趋势：{first} → {last}"
        elif metrics:
            trend = f"近 {len(metrics)} 日 PUE 趋势：{metrics[0].pue}"

        return PueSnapshot(
            date=current.record_date,
            pue=current.pue,
            it_energy=current.it_energy,
            total_energy=current.total_energy,
            cooling_energy=current.cooling_energy,
            carbon_emission=current.carbon_emission,
            trend=trend,
        )

    async def pue_trend(self, days: int = 30) -> list[PueTrendPoint]:
        """PUE 趋势（默认近 30 天，适配大屏时间轴）。"""
        end = date.today()
        start = end - timedelta(days=days)
        metrics = await self._uow.energy_metrics.list_by_range(start, end)
        return [
            PueTrendPoint(
                record_date=item.record_date, pue=item.pue, total_energy=item.total_energy
            )
            for item in metrics
        ]

    async def carbon_summary(self, year: int | None = None) -> CarbonSummary:
        """碳排核算：年度累计碳排 + 平均 PUE + 累计能耗（聚合下推到数据库）。"""
        target_year = year or date.today().year
        summary = await self._uow.energy_metrics.yearly_summary(target_year)
        # MySQL 的 AVG(DECIMAL(10,4)) 会给出 8 位小数（1.30000000），PUE 统一保留 2 位
        summary["avg_pue"] = summary["avg_pue"].quantize(Decimal("0.01"))
        return CarbonSummary(year=target_year, **summary)
