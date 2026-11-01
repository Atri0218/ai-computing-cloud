"""资源池接口：列表、配额分配、利用率监控。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.api.deps import KeywordDep, PaginationDep, PoolServiceDep, require_permissions
from app.core.response import UnifiedApiRoute
from app.schemas.common import Page
from app.schemas.pool import (
    PoolStatus,
    PoolType,
    QuotaAllocateIn,
    ResourcePoolCreate,
    ResourcePoolOut,
    ResourcePoolUpdate,
    UtilizationPoint,
)

router = APIRouter(
    prefix="/pools",
    tags=["资源池"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("pool:view"))],
)
manage_only = Depends(require_permissions("pool:manage"))


@router.get("", response_model=Page[ResourcePoolOut], summary="资源池列表")
async def list_pools(
    pagination: PaginationDep,
    service: PoolServiceDep,
    pool_type: PoolType | None = Query(default=None, description="按池类型过滤"),
    status: PoolStatus | None = Query(default=None, description="按状态过滤"),
    keyword: KeywordDep = None,
) -> Page[ResourcePoolOut]:
    return await service.list_pools(pagination, pool_type=pool_type, status=status, keyword=keyword)


@router.get("/utilization", response_model=list[UtilizationPoint], summary="利用率监控")
async def utilization(service: PoolServiceDep) -> list[UtilizationPoint]:
    return await service.utilization()


@router.post(
    "/quota", response_model=ResourcePoolOut, summary="配额分配", dependencies=[manage_only]
)
async def allocate_quota(payload: QuotaAllocateIn, service: PoolServiceDep) -> ResourcePoolOut:
    return await service.allocate_quota(payload)


@router.get("/{pool_id}", response_model=ResourcePoolOut, summary="资源池详情")
async def get_pool(pool_id: int, service: PoolServiceDep) -> ResourcePoolOut:
    return await service.get_pool(pool_id)


@router.post(
    "",
    response_model=ResourcePoolOut,
    status_code=201,
    summary="新建资源池",
    dependencies=[manage_only],
)
async def create_pool(payload: ResourcePoolCreate, service: PoolServiceDep) -> ResourcePoolOut:
    return await service.create_pool(payload)


@router.patch(
    "/{pool_id}", response_model=ResourcePoolOut, summary="修改资源池", dependencies=[manage_only]
)
async def update_pool(
    pool_id: int, payload: ResourcePoolUpdate, service: PoolServiceDep
) -> ResourcePoolOut:
    return await service.update_pool(pool_id, payload)


@router.delete("/{pool_id}", status_code=204, summary="删除资源池", dependencies=[manage_only])
async def delete_pool(pool_id: int, service: PoolServiceDep) -> None:
    await service.delete_pool(pool_id)
