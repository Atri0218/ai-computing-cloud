"""运营看板接口：算力利用率、任务吞吐、能效趋势聚合。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import (
    CurrentUser,
    DashboardServiceDep,
    customer_scope,
    require_permissions,
)
from app.core.response import UnifiedApiRoute
from app.services.dashboard import DashboardOverview

router = APIRouter(
    prefix="/dashboard",
    tags=["运营看板"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("dashboard:view"))],
)


@router.get("/overview", response_model=DashboardOverview, summary="看板首屏聚合")
async def overview(service: DashboardServiceDep, user: CurrentUser) -> DashboardOverview:
    """聚合返回：大屏首屏只发一次请求，降低抖动。

    客户角色由 ``customer_scope`` 收敛到本人任务口径，平台侧设备/告警/能耗不下发。
    """
    return await service.overview(customer_id=customer_scope(user))
