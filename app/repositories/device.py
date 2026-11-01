"""设备 Repository。"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import func, select

from app.models.device import Device
from app.repositories.base import BaseRepository


class DeviceRepository(BaseRepository[Device]):
    """算力设备数据访问。"""

    model = Device
    keyword_fields = ("device_code", "model", "gpu_model", "rack_id")

    async def list_by_rack(self, rack_id: str) -> list[Device]:
        """机柜视图：列出同一机柜下的所有设备。"""
        return await self.list_all(filters={"rack_id": rack_id}, order_by="device_code")

    async def code_map(self, device_ids: Iterable[int]) -> dict[int, str]:
        """批量取设备编码：给只存 device_id 的表（告警、指标）补出人能认的标识。

        一次 IN 查询而不是每行查一次：告警一页 20 条，逐条查就是 20 次往返。
        """
        ids = list(dict.fromkeys(device_ids))
        if not ids:
            return {}
        stmt = select(Device.id, Device.device_code).where(Device.id.in_(ids))
        rows = await self._session.execute(stmt)
        return {device_id: code for device_id, code in rows.all()}

    async def count_by_status(self) -> dict[str, int]:
        """设备状态分布，供运营看板使用（单次 GROUP BY，不做 N 次 count）。"""
        stmt = select(Device.status, func.count()).group_by(Device.status)
        rows = await self._session.execute(stmt)
        return {status: int(count) for status, count in rows.all()}
