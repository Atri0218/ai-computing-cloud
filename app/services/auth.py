"""认证服务：登录、注册、刷新 token、当前用户解析。"""

from __future__ import annotations

from app.core.config import settings
from app.core.logging import get_logger
from app.core.security import (
    TOKEN_TYPE_REFRESH,
    assert_token_version,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.db.uow import UnitOfWork
from app.exceptions import ConflictError, UnauthorizedError
from app.models.user import User
from app.schemas.common import RefreshIn, TokenOut
from app.schemas.user import RegisterIn

logger = get_logger("auth")


class AuthService:
    """认证业务。只依赖 UoW，不接触 Session / Request。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def login(self, username: str, password: str) -> TokenOut:
        """用户名密码登录。

        安全细节：用户不存在与密码错误返回同一句文案，避免账号枚举。
        """
        user = await self._uow.users.get_by_username(username)
        if (
            user is None
            or user.status != "enabled"
            or not verify_password(password, user.password_hash)
        ):
            raise UnauthorizedError("用户名或密码错误")

        return self._issue_tokens(user)

    async def register(self, payload: RegisterIn) -> TokenOut:
        """客户自助注册：注册成功后直接签发 token（免二次登录）。

        安全要点：
        1. role / status 在这里写死为 customer / enabled，入参里根本没有这两个字段，
           即使客户端多传也会被 Pydantic 忽略（extra=ignore）；
        2. 用户名重复在应用层先判一次给出友好提示，数据库唯一索引作为并发兜底；
        3. 后续如需审核制，把 status 改成 "pending" 并让 login 校验 status=="enabled"
           即可，login 已经做了这层判断，无需改动。
        """
        if await self._uow.users.exists(username=payload.username):
            raise ConflictError("用户名已存在")

        user = await self._uow.users.add(
            User(
                username=payload.username,
                # 密码哈希必须由服务端做，绝不相信客户端传来的任何 hash
                password_hash=hash_password(payload.password),
                real_name=payload.real_name,
                phone=payload.phone,
                role="customer",
                status="enabled",
            )
        )
        # 注册即建客户，钱包必须同事务开出来：晚一步开户，客户第一次提交任务就会
        # 撞上"没有钱包"，而那次提交本来是该正常扣款的。
        await self._uow.wallets.open_for_customer(user.id)
        await self._uow.commit()
        return self._issue_tokens(user)

    async def refresh(self, payload: RefreshIn) -> TokenOut:
        """用 refresh token 换发新的一对 token（refresh token 同时轮换）。"""
        decoded = decode_token(payload.refresh_token, expected_type=TOKEN_TYPE_REFRESH)
        user_id = int(decoded["sub"])
        user = await self._uow.users.get_or_raise(user_id, "用户")
        # 版本校验必须在换发之前：否则登出后旧 refresh token 还能续出新 access token
        assert_token_version(decoded, user.token_version)
        return self._issue_tokens(user)

    async def logout(self, user: User) -> None:
        """登出：自增版本号，让该用户此前签发的 access / refresh token 全部立即失效。"""
        user.token_version += 1
        await self._uow.commit()
        logger.info("用户登出，token_version=%s, id=%s", user.token_version, user.id)

    @staticmethod
    def _issue_tokens(user: User) -> TokenOut:
        """登录/注册/刷新三条路径共用同一套 token 口径，避免三处各写一遍有效期。"""
        return TokenOut(
            access_token=create_access_token(
                str(user.id), role=user.role, org_id=user.org_id, token_version=user.token_version
            ),
            refresh_token=create_refresh_token(str(user.id), token_version=user.token_version),
            token_type="bearer",
            expires_in=settings.access_token_expire_minutes * 60,
        )


def make_password_hash(raw_password: str) -> str:
    """密码哈希（供用户创建复用，保持哈希参数唯一来源）。"""
    return hash_password(raw_password)


__all__ = ["AuthService", "make_password_hash"]
