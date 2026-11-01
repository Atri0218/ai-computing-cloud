"""设备服务。"""

from __future__ import annotations

from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import ConflictError
from app.models.device import Device
from app.models.device_metric import DeviceMetric
from app.schemas.common import Page
from app.schemas.device import (
    DeviceCreate,
    DeviceMetricCreate,
    DeviceMetricOut,
    DeviceOut,
    DeviceStatusOut,
    DeviceUpdate,
)


class DeviceService:
    """算力设备纳管业务。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def list_devices(
        self,
        pagination: PaginationParams,
        *,
        device_type: str | None = None,
        status: str | None = None,
        rack_id: str | None = None,
        keyword: str | None = None,
    ) -> Page[DeviceOut]:
        items, total = await self._uow.devices.paginate(
            filters={"device_type": device_type, "status": status, "rack_id": rack_id},
            keyword=keyword,
            offset=pagination.offset,
            limit=pagination.limit,
            order_by="-id",
        )
        return Page(
            items=[DeviceOut.model_validate(item) for item in items],
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    async def get_device(self, device_id: int) -> DeviceOut:
        device = await self._uow.devices.get_or_raise(device_id, "设备")
        return DeviceOut.model_validate(device)

    async def create_device(self, payload: DeviceCreate) -> DeviceOut:
        """设备纳管：编码唯一性在应用层先判一次（给出友好提示），
        数据库唯一索引作为最终兜底（并发下由 IntegrityError 转 409）。"""
        if await self._uow.devices.exists(device_code=payload.device_code):
            raise ConflictError("设备编码已存在")
        device = await self._uow.devices.add(Device(**payload.model_dump()))
        await self._uow.commit()
        return DeviceOut.model_validate(device)

    async def update_device(self, device_id: int, payload: DeviceUpdate) -> DeviceOut:
        device = await self._uow.devices.get_or_raise(device_id, "设备")
        for field, value in payload.model_dump(exclude_unset=True).items():
            setattr(device, field, value)
        await self._uow.commit()
        return DeviceOut.model_validate(device)

    async def delete_device(self, device_id: int) -> None:
        """删除设备：指标与告警由 t_device_metric / t_alert 的 ON DELETE CASCADE 清掉。"""
        device = await self._uow.devices.get_or_raise(device_id, "设备")
        await self._uow.devices.delete(device)
        await self._uow.commit()

    async def list_by_rack(self, rack_id: str) -> list[DeviceOut]:
        """机柜视图：返回同机柜设备清单。"""
        devices = await self._uow.devices.list_by_rack(rack_id)
        return [DeviceOut.model_validate(device) for device in devices]

    async def latest_metrics(
        self, device_id: int, metric_type: str | None = None, limit: int = 100
    ) -> list[DeviceMetricOut]:
        metrics = await self._uow.device_metrics.list_latest(
            device_id=device_id, metric_type=metric_type, limit=limit
        )
        return [DeviceMetricOut.model_validate(metric) for metric in metrics]

    async def device_status(self, device_id: int, recent: int = 20) -> DeviceStatusOut:
        """设备实时状态（设计文档 3.2：GET /devices/{id}/status）。

        一次给全：设备当前状态 + 最新一条读数 + 最近 N 条曲线 + 未闭环告警数，
        前端实时状态页只需一个请求。
        """
        device = await self._uow.devices.get_or_raise(device_id, "设备")
        rows = await self._uow.device_metrics.list_latest(device_id=device_id, limit=recent)
        items = [DeviceMetricOut.model_validate(row) for row in rows]
        return DeviceStatusOut(
            device_id=device.id,
            device_code=device.device_code,
            status=device.status,
            collect_time=items[0].collect_time if items else None,
            latest=items[0] if items else None,
            recent=items,
            open_alert_count=await self._uow.alerts.count_open_by_device(device_id),
        )

    async def report_metric(self, payload: DeviceMetricCreate) -> DeviceMetricOut:
        """指标上报（采集器接口）。"""
        await self._uow.devices.get_or_raise(payload.device_id, "设备")
        metric = await self._uow.device_metrics.add(DeviceMetric(**payload.model_dump()))
        await self._uow.commit()
        return DeviceMetricOut.model_validate(metric)
