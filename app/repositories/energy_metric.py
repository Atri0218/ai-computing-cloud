"""能效指标 Repository。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select

from app.models.energy_metric import EnergyMetric
from app.repositories.base import BaseRepository


class EnergyMetricRepository(BaseRepository[EnergyMetric]):
    """能效指标数据访问：以日期为主键语义，按区间聚合。"""

    model = EnergyMetric

    async def get_by_date(self, record_date: date) -> EnergyMetric | None:
        stmt = select(EnergyMetric).where(EnergyMetric.record_date == record_date).limit(1)
        return await self._session.scalar(stmt)

    async def list_by_range(self, start: date, end: date) -> list[EnergyMetric]:
        """PUE / 能耗趋势：按日期正序返回区间内数据。"""
        stmt = (
            select(EnergyMetric)
            .where(EnergyMetric.record_date >= start, EnergyMetric.record_date <= end)
            .order_by(EnergyMetric.record_date.asc())
        )
        rows = await self._session.scalars(stmt)
        return list(rows)

    async def yearly_summary(self, year: int) -> dict[str, Decimal]:
        """年度汇总：累计碳排、平均 PUE、累计能耗。

        一次查询返回三个聚合值，避免大屏首屏发起三次请求；
        保留 Decimal 精度，不做 float 转换（能耗/金额类数据禁止 float 中间态）。
        """
        stmt = select(
            func.sum(EnergyMetric.carbon_emission),
            func.avg(EnergyMetric.pue),
            func.sum(EnergyMetric.total_energy),
        ).where(func.extract("year", EnergyMetric.record_date) == year)
        carbon, avg_pue, energy = (await self._session.execute(stmt)).one()
        return {
            "total_carbon": Decimal(carbon or 0),
            "avg_pue": Decimal(avg_pue or 0),
            "total_energy": Decimal(energy or 0),
        }
