"""角色权限矩阵接口。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import RbacServiceDep, require_permissions
from app.core.response import UnifiedApiRoute
from app.schemas.rbac import PermissionMatrixOut, RolePermissionsIn, RolePermissionsOut

router = APIRouter(
    prefix="/roles",
    tags=["系统管理-角色"],
    route_class=UnifiedApiRoute,
    # 矩阵是"谁能调哪些接口"的最高一层配置，读写都只给平台管理员。
    # 这里复用 system:user:manage 而不是新造一个 system:role:manage：那个新码同样要由
    # 这张矩阵来授权，于是它成了第二个"摘掉之后没有任何角色能改回来"的锁。
    # 复用守门码意味着一件事——能改权限的人，必然也管得着用户，这两件事本来就该同权重。
    dependencies=[Depends(require_permissions("system:user:manage"))],
)


@router.get("/permissions", response_model=PermissionMatrixOut, summary="角色权限矩阵")
async def read_permission_matrix(service: RbacServiceDep) -> PermissionMatrixOut:
    """码表 + 四个角色的当前勾选，供"系统管理 > 角色管理"渲染整张表。"""
    return await service.get_matrix()


@router.put(
    "/{role}/permissions",
    response_model=RolePermissionsOut,
    summary="设置角色权限码（整体替换）",
)
async def replace_role_permissions(
    role: str, payload: RolePermissionsIn, service: RbacServiceDep
) -> RolePermissionsOut:
    """把某一列勾选整体写回。下一个请求就按新矩阵鉴权，不需要重启。"""
    return await service.replace_role_permissions(role, payload.codes)
