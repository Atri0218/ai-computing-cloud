"""资源池接口：列表、配额分配、利用率监控。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    CurrentUser,
    KeywordDep,
    PaginationDep,
    PoolServiceDep,
    require_permissions,
)
from app.core.response import UnifiedApiRoute
from app.schemas.common import Page
from app.schemas.pool import (
    PoolStatus,
    PoolType,
    QuotaAllocateIn,
    QuotaOut,
    QuotaUpdateIn,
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


@router.get("/quota", response_model=Page[QuotaOut], summary="配额列表")
async def list_quotas(
    pagination: PaginationDep,
    service: PoolServiceDep,
    pool_id: int | None = Query(default=None, description="按资源池过滤"),
    customer_id: int | None = Query(default=None, description="按客户过滤"),
) -> Page[QuotaOut]:
    """配额的"账本"：谁在哪个池分到多少、已用多少、还剩多少。"""
    return await service.list_quotas(pagination, pool_id=pool_id, customer_id=customer_id)


@router.post(
    "/quota",
    response_model=QuotaOut,
    status_code=201,
    summary="配额分配",
    dependencies=[manage_only],
)
async def allocate_quota(
    payload: QuotaAllocateIn, service: PoolServiceDep, user: CurrentUser
) -> QuotaOut:
    """给某客户在某池设额度上限；分配人取当前登录用户，不由前端传。"""
    return await service.allocate_quota(payload, created_by=user.id)


@router.patch(
    "/quota/{quota_id}",
    response_model=QuotaOut,
    summary="调整配额",
    dependencies=[manage_only],
)
async def update_quota(
    quota_id: int, payload: QuotaUpdateIn, service: PoolServiceDep
) -> QuotaOut:
    return await service.update_quota(quota_id, payload)


@router.delete(
    "/quota/{quota_id}", status_code=204, summary="回收配额", dependencies=[manage_only]
)
async def delete_quota(quota_id: int, service: PoolServiceDep) -> None:
    await service.delete_quota(quota_id)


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
