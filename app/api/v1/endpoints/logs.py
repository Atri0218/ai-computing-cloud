"""管理员日志中心：用户行为审计和系统运行日志。"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    AuditLogServiceDep,
    PaginationDep,
    SystemLogServiceDep,
    require_permissions,
)
from app.core.response import UnifiedApiRoute
from app.schemas.common import Page
from app.schemas.logs import AuditLogOut, SystemLogOut

router = APIRouter(
    prefix="/system/logs",
    tags=["系统管理-日志中心"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("system:user:manage"))],
)


@router.get("/audit", response_model=Page[AuditLogOut], summary="用户行为审计日志")
async def audit_logs(
    pagination: PaginationDep,
    service: AuditLogServiceDep,
    user_id: int | None = Query(default=None),
    module: str | None = Query(default=None, max_length=64),
    action: str | None = Query(default=None, max_length=96),
    success: bool | None = Query(default=None),
    request_id: str | None = Query(default=None, max_length=64),
    trace_id: str | None = Query(default=None, max_length=64),
    start_time: datetime | None = Query(default=None),
    end_time: datetime | None = Query(default=None),
    keyword: str | None = Query(default=None, max_length=64),
) -> Page[AuditLogOut]:
    return await service.list_logs(
        pagination,
        user_id=user_id,
        module=module,
        action=action,
        success=success,
        request_id=request_id,
        trace_id=trace_id,
        start_time=start_time,
        end_time=end_time,
        keyword=keyword,
    )


@router.get("/system", response_model=list[SystemLogOut], summary="系统运行 JSON 日志")
async def system_logs(
    service: SystemLogServiceDep,
    level: str | None = Query(default=None, max_length=16),
    event: str | None = Query(default=None, max_length=128),
    keyword: str | None = Query(default=None, max_length=128),
    request_id: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[SystemLogOut]:
    return service.list_logs(
        level=level,
        event=event,
        keyword=keyword,
        request_id=request_id,
        limit=limit,
    )
