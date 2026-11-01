"""角色权限矩阵 Repository。

事务边界说明：Repository 只做 flush，不 commit；提交点由 ``RbacService.replace_role_permissions``
划定——它还要在同一事务里先补齐没播种的角色，拆开提交就会出现
"别的角色补好了、这次改的角色还没写进去"的半份矩阵。
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import delete, select

from app.models.role_permission import RolePermission
from app.repositories.base import BaseRepository


class RolePermissionRepository(BaseRepository[RolePermission]):
    """t_role_permission 单表访问。整表只有"角色数 × 权限码数"行，读侧一次拉全。"""

    model = RolePermission

    async def list_pairs(self) -> list[tuple[str, str]]:
        """全表 (权限码, 角色) 对。

        鉴权要问"这个码给了谁"，按码过滤看着更省，但那样每次请求都得知道命中了哪些码
        才能拼 IN；矩阵总共几十行，一次 SELECT 读完在应用里切成字典，比按请求拼条件简单。
        """
        stmt = select(RolePermission.code, RolePermission.role).order_by(
            RolePermission.code, RolePermission.role
        )
        return [(code, role) for code, role in await self._session.execute(stmt)]

    async def delete_role(self, role: str) -> None:
        """清空某角色的授权行（不含提交，由服务层在同一事务里接着写新行）。"""
        await self._session.execute(delete(RolePermission).where(RolePermission.role == role))
        await self._session.flush()

    async def grant(self, role: str, codes: Iterable[str]) -> None:
        """给某角色批量授权。重复码由唯一键挡住，所以调用方必须先去过重。"""
        self._session.add_all(
            [RolePermission(role=role, code=code) for code in dict.fromkeys(codes)]
        )
        await self._session.flush()
