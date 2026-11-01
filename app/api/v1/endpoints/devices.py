"""算力设备接口：列表、机柜视图、实时状态、指标上报。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.api.deps import DeviceServiceDep, KeywordDep, PaginationDep, require_permissions
from app.core.response import UnifiedApiRoute
from app.schemas.common import Page
from app.schemas.device import (
    DeviceCreate,
    DeviceMetricCreate,
    DeviceMetricOut,
    DeviceOut,
    DeviceStatus,
    DeviceStatusOut,
    DeviceType,
    DeviceUpdate,
    MetricType,
)

router = APIRouter(
    prefix="/devices",
    tags=["设备管理"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("device:view"))],
)
# 写操作单独要求 manage 权限：读多写少，权限粒度更贴合实际使用
manage_only = Depends(require_permissions("device:manage"))


@router.get("", response_model=Page[DeviceOut], summary="设备列表")
async def list_devices(
    pagination: PaginationDep,
    service: DeviceServiceDep,
    device_type: DeviceType | None = Query(default=None, description="按类型过滤"),
    status: DeviceStatus | None = Query(default=None, description="按状态过滤"),
    rack_id: str | None = Query(default=None, description="按机柜过滤"),
    keyword: KeywordDep = None,
) -> Page[DeviceOut]:
    return await service.list_devices(
        pagination, device_type=device_type, status=status, rack_id=rack_id, keyword=keyword
    )


@router.get("/rack/{rack_id}", response_model=list[DeviceOut], summary="机柜视图")
async def list_by_rack(rack_id: str, service: DeviceServiceDep) -> list[DeviceOut]:
    return await service.list_by_rack(rack_id)


@router.get("/{device_id}/status", response_model=DeviceStatusOut, summary="设备实时状态")
async def device_status(
    device_id: int,
    service: DeviceServiceDep,
    recent: int = Query(default=20, ge=1, le=200, description="携带的最近指标条数"),
) -> DeviceStatusOut:
    """设计文档 3.2 要求的设备实时状态：当前状态 + 最新读数 + 最近序列 + 未闭环告警数。"""
    return await service.device_status(device_id, recent=recent)


@router.get("/{device_id}/metrics", response_model=list[DeviceMetricOut], summary="设备实时指标")
async def device_metrics(
    device_id: int,
    service: DeviceServiceDep,
    metric_type: MetricType | None = Query(default=None, description="按指标类型过滤"),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[DeviceMetricOut]:
    return await service.latest_metrics(device_id, metric_type=metric_type, limit=limit)


@router.post(
    "/metrics",
    response_model=DeviceMetricOut,
    status_code=201,
    summary="指标上报",
    dependencies=[manage_only],
)
async def report_metric(payload: DeviceMetricCreate, service: DeviceServiceDep) -> DeviceMetricOut:
    return await service.report_metric(payload)


@router.get("/{device_id}", response_model=DeviceOut, summary="设备详情")
async def get_device(device_id: int, service: DeviceServiceDep) -> DeviceOut:
    return await service.get_device(device_id)


@router.post(
    "", response_model=DeviceOut, status_code=201, summary="设备纳管", dependencies=[manage_only]
)
async def create_device(payload: DeviceCreate, service: DeviceServiceDep) -> DeviceOut:
    return await service.create_device(payload)


@router.patch(
    "/{device_id}", response_model=DeviceOut, summary="修改设备", dependencies=[manage_only]
)
async def update_device(
    device_id: int, payload: DeviceUpdate, service: DeviceServiceDep
) -> DeviceOut:
    return await service.update_device(device_id, payload)


@router.delete("/{device_id}", status_code=204, summary="删除设备", dependencies=[manage_only])
async def delete_device(device_id: int, service: DeviceServiceDep) -> None:
    await service.delete_device(device_id)
