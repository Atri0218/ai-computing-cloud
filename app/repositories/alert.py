"""告警 Repository。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.sql import ColumnElement

from app.models.alert import Alert
from app.models.device import Device
from app.repositories.base import BaseRepository


class AlertRepository(BaseRepository[Alert]):
    """告警数据访问。"""

    model = Alert
    keyword_fields = ("content",)

    def _keyword_extras(self, text: str) -> list[ColumnElement[bool]]:
        """按设备编码搜告警：t_alert 只存 device_id，编码在 t_device 上。

        用 IN 子查询而不是 JOIN，count 才不需要 distinct —— total 与当页条数必须同源。
        """
        return [
            Alert.device_id.in_(
                select(Device.id).where(self.keyword_like(Device.device_code, text))
            )
        ]

    async def list_by_ids(self, ids: list[int]) -> list[Alert]:
        """批量按主键取告警。报障分诊台用它把生成的那条告警带出来，避免逐行反查。"""
        if not ids:
            return []
        stmt = select(Alert).where(Alert.id.in_(ids))
        return list(await self._session.scalars(stmt))

    async def count_by_level(self) -> dict[str, int]:
        """告警级别分布（看板/告警中心使用）。"""
        stmt = select(Alert.level, func.count()).group_by(Alert.level)
        rows = await self._session.execute(stmt)
        return {level: int(count) for level, count in rows.all()}

    async def count_open(self) -> int:
        """未闭环告警数（设计文档 4.8：status 0 未处理）。"""
        total = await self._session.scalar(
            select(func.count()).select_from(Alert).where(Alert.status == "open")
        )
        return int(total or 0)

    async def count_open_by_device(self, device_id: int) -> int:
        """单设备未闭环告警数：设备实时状态接口用它给出告警上下文。"""
        total = await self._session.scalar(
            select(func.count())
            .select_from(Alert)
            .where(Alert.device_id == device_id, Alert.status == "open")
        )
        return int(total or 0)

    async def summary_in_range(self, start: date, end_exclusive: date) -> dict[str, object]:
        """告警月报聚合：总数、未闭环数和级别分布。"""
        conditions = [Alert.alert_time >= start, Alert.alert_time < end_exclusive]
        total = await self._session.scalar(
            select(func.count()).select_from(Alert).where(*conditions)
        )
        open_count = await self._session.scalar(
            select(func.count()).select_from(Alert).where(*conditions, Alert.status == "open")
        )
        rows = await self._session.execute(
            select(Alert.level, func.count()).where(*conditions).group_by(Alert.level)
        )
        return {
            "total": int(total or 0),
            "open_count": int(open_count or 0),
            "by_level": {str(level): int(count) for level, count in rows.all()},
        }
