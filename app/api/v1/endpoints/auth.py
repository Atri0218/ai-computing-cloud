"""认证接口。"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import AuthServiceDep, CurrentUser, RbacServiceDep
from app.core.response import UnifiedApiRoute
from app.schemas.common import LoginIn, RefreshIn, TokenOut
from app.schemas.user import MeOut, RegisterIn

router = APIRouter(prefix="/auth", tags=["认证"], route_class=UnifiedApiRoute)


@router.post("/login", response_model=TokenOut, summary="用户名密码登录")
async def login(payload: LoginIn, service: AuthServiceDep) -> TokenOut:
    return await service.login(payload.username, payload.password)


@router.post("/register", response_model=TokenOut, summary="客户自助注册（注册即登录）")
async def register(payload: RegisterIn, service: AuthServiceDep) -> TokenOut:
    """公开接口，不需要 token。

    角色由服务端固定为 customer；注册成功直接返回 token，前端免二次登录。
    """
    return await service.register(payload)


@router.post("/refresh", response_model=TokenOut, summary="刷新 token")
async def refresh(payload: RefreshIn, service: AuthServiceDep) -> TokenOut:
    return await service.refresh(payload)


@router.post("/logout", summary="登出（使当前用户已签发的 token 全部失效）")
async def logout(user: CurrentUser, service: AuthServiceDep) -> None:
    """需要有效 access token：登出后该用户的旧 access / refresh token 一律 401。

    返回 None，由统一响应包装成 {code:0,message:"ok",data:null}；不额外造 LogoutOut 壳子。
    """
    await service.logout(user)


@router.get("/me", response_model=MeOut, summary="当前登录用户（含权限码）")
async def read_current_user(user: CurrentUser, service: RbacServiceDep) -> MeOut:
    """实体本身交给 Pydantic（from_attributes=True），权限码按矩阵现算后挂上去。

    为什么在这里下发而不是让前端继续按 role 硬编码：权限矩阵进了 ``t_role_permission``
    就是数据了。前端那份 role→码的镜像只认代码里写死的四组人，管理员在角色管理页
    改完，菜单、路由守卫、按钮显隐还是旧样子——"点了才 403"就是这么来的。
    """
    return MeOut.model_validate(user).model_copy(
        update={"permissions": await service.permissions_of(user.role)}
    )
