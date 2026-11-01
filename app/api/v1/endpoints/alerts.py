"""告警接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    AlertServiceDep,
    CurrentUser,
    KeywordDep,
    PaginationDep,
    require_permissions,
)
from app.core.response import UnifiedApiRoute
from app.schemas.alert import (
    AlertCreate,
    AlertHandleIn,
    AlertLevel,
    AlertOut,
    AlertStats,
    AlertStatus,
)
from app.schemas.common import Page

router = APIRouter(
    prefix="/alerts",
    tags=["运行告警"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("alert:view"))],
)
handle_only = Depends(require_permissions("alert:handle"))


@router.get("/stats", response_model=AlertStats, summary="告警统计")
async def stats(service: AlertServiceDep) -> AlertStats:
    return await service.stats()


@router.get("", response_model=Page[AlertOut], summary="告警列表")
async def list_alerts(
    pagination: PaginationDep,
    service: AlertServiceDep,
    device_id: int | None = Query(default=None),
    level: AlertLevel | None = Query(default=None, description="按级别过滤"),
    status: AlertStatus | None = Query(default=None, description="按处理状态过滤"),
    keyword: KeywordDep = None,
) -> Page[AlertOut]:
    return await service.list_alerts(
        pagination, device_id=device_id, level=level, status=status, keyword=keyword
    )


@router.post("", response_model=AlertOut, status_code=201, summary="上报告警")
async def create_alert(payload: AlertCreate, service: AlertServiceDep) -> AlertOut:
    return await service.create_alert(payload)


@router.patch(
    "/{alert_id}/handle", response_model=AlertOut, summary="处理告警", dependencies=[handle_only]
)
async def handle_alert(
    alert_id: int, payload: AlertHandleIn, service: AlertServiceDep, user: CurrentUser
) -> AlertOut:
    """处理人取当前登录用户，避免前端伪造 handler_id。"""
    return await service.handle(alert_id, user.id, payload)
