"""用户与机构管理接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    CurrentUser,
    KeywordDep,
    PaginationDep,
    UserServiceDep,
    require_permissions,
)
from app.core.response import UnifiedApiRoute
from app.schemas.common import Page
from app.schemas.user import (
    CustomerOption,
    Role,
    UserCreate,
    UserOut,
    UserStatus,
    UserUpdate,
)

router = APIRouter(prefix="/users", tags=["系统管理-用户"], route_class=UnifiedApiRoute)
# 权限按路由声明而不是挂在 router 上：整表 /users 含手机号，只有 admin 能读；
# 而客户下拉只给 id + 展示名，建订单、分配配额、代客提交任务的运营/调度角色都要用，
# 挂在一个 router 级依赖上没法既收紧又放宽。
admin_only = Depends(require_permissions("system:user:manage"))
option_readers = Depends(require_permissions("customer:read"))


@router.get(
    "/customer-options",
    response_model=list[CustomerOption],
    summary="客户下拉选项",
    dependencies=[option_readers],
)
async def list_customer_options(service: UserServiceDep) -> list[CustomerOption]:
    """轻量选项接口：只返回启用状态客户的 id 与展示名，不含手机号。

    注意路径必须声明在 ``/{user_id}`` 之前，否则会被路径参数吞掉（转 int 失败 → 422）。
    """
    return await service.list_customer_options()


@router.get("", response_model=Page[UserOut], summary="用户列表", dependencies=[admin_only])
async def list_users(
    pagination: PaginationDep,
    service: UserServiceDep,
    role: Role | None = Query(default=None, description="按角色过滤"),
    status: UserStatus | None = Query(default=None, description="按状态过滤"),
    org_id: int | None = Query(default=None, description="按机构过滤"),
    keyword: KeywordDep = None,
) -> Page[UserOut]:
    return await service.list_users(
        pagination, role=role, status=status, org_id=org_id, keyword=keyword
    )


@router.post(
    "",
    response_model=UserOut,
    status_code=201,
    summary="新建用户",
    dependencies=[admin_only],
)
async def create_user(payload: UserCreate, service: UserServiceDep) -> UserOut:
    return await service.create_user(payload)


@router.get("/{user_id}", response_model=UserOut, summary="用户详情", dependencies=[admin_only])
async def get_user(user_id: int, service: UserServiceDep) -> UserOut:
    return await service.get_user(user_id)


@router.patch("/{user_id}", response_model=UserOut, summary="修改用户", dependencies=[admin_only])
async def update_user(user_id: int, payload: UserUpdate, service: UserServiceDep) -> UserOut:
    return await service.update_user(user_id, payload)


@router.delete("/{user_id}", status_code=204, summary="删除用户", dependencies=[admin_only])
async def delete_user(user_id: int, service: UserServiceDep, _: CurrentUser) -> None:
    """删除为幂等操作，返回 204 无 body（统一信封包装时 data 为 null）。"""
    await service.delete_user(user_id)
