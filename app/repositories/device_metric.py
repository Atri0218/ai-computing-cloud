"""设备运行指标 Repository。"""

from __future__ import annotations

from app.models.device_metric import DeviceMetric
from app.repositories.base import BaseRepository


class DeviceMetricRepository(BaseRepository[DeviceMetric]):
    """时序指标访问：只查最近 N 条，避免拉取全量历史。"""

    model = DeviceMetric

    async def list_latest(
        self,
        *,
        device_id: int | None = None,
        metric_type: str | None = None,
        limit: int = 100,
    ) -> list[DeviceMetric]:
        """按采集时间倒序取最新指标（实时状态页 / 大屏使用）。"""
        return await self.list_all(
            filters={"device_id": device_id, "metric_type": metric_type},
            order_by="-collect_time",
            limit=limit,
        )
