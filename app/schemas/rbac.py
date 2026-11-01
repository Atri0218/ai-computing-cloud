"""角色权限矩阵 Schema。"""

from __future__ import annotations

from pydantic import Field

from app.schemas.common import AppBaseModel


class PermissionCatalogItem(AppBaseModel):
    """一个权限码：码名、中文名、所属模块（与侧边菜单分组同名）。"""

    code: str
    label: str
    module: str


class RolePermissionsIn(AppBaseModel):
    """整体替换某角色的权限码。

    允许空数组：把某个角色的能力全部收掉是一种正当配置（例如暂停客户自助支付），
    不该被"至少选一个"这种校验挡住。重复码由服务端去重，前端勾选框本身不会重复提交。
    """

    codes: list[str] = Field(
        default_factory=list,
        max_length=64,
        description="该角色应具有的权限码，整体替换而不是增量增删",
    )


class RolePermissionsOut(AppBaseModel):
    role: str
    label: str
    codes: list[str]


class PermissionMatrixOut(AppBaseModel):
    """矩阵页要渲染的全部内容。

    ``seeded`` 是给页面说真话用的：``t_role_permission`` 是后加的一张表，迁移没跑到的
    库里它一行都没有，此时后端按代码里的默认矩阵鉴权。矩阵页如果把这默认值显示成
    "库里的配置"，管理员就会以为已经落库、改完别的角色才发现兜底失效。
    """

    permissions: list[PermissionCatalogItem]
    modules: list[str] = Field(description="分组名，按码表里首次出现的顺序")
    roles: list[RolePermissionsOut]
    protected_codes: list[str] = Field(description="不许从平台管理员摘掉的码")
    seeded: bool = Field(description="矩阵是否已落库；False 表示当前显示的是代码默认值")
