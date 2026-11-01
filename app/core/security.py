"""安全工具：密码哈希（Argon2id）+ JWT 双 token 签发/校验。

选型说明：密码哈希弃用 passlib[bcrypt]（bcrypt 4.x 与 passlib 1.7.4 存在兼容性告警），
改用 argon2-cffi 直接调用；JWT 用 PyJWT（比 python-jose 维护更活跃）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import settings
from app.core.logging import get_logger
from app.exceptions import UnauthorizedError

logger = get_logger("security")

# JWT payload 是自由结构的 JSON 对象，静态类型无法穷举其取值，
# 因此这里是全项目唯一允许使用 Any 的位置。
JwtPayload = dict[str, Any]

_password_hasher = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=4)
TOKEN_TYPE_ACCESS = "access"
TOKEN_TYPE_REFRESH = "refresh"


def hash_password(raw_password: str) -> str:
    """生成 Argon2id 哈希（自带随机盐，不需要单独存盐字段）。"""
    return _password_hasher.hash(raw_password)


def verify_password(raw_password: str, password_hash: str) -> bool:
    """校验密码。任何异常都视为失败，避免把内部错误暴露给调用方。"""
    try:
        return _password_hasher.verify(password_hash, raw_password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def create_access_token(
    subject: str,
    *,
    role: str,
    org_id: int | None = None,
    token_version: int = 0,
    expires_delta: timedelta | None = None,
) -> str:
    """签发 access token：只放鉴权必需的最小声明，避免 token 膨胀。"""
    expire = datetime.now(UTC) + (
        expires_delta or timedelta(minutes=settings.access_token_expire_minutes)
    )
    payload: JwtPayload = {
        "sub": subject,
        "role": role,
        "org_id": org_id,
        "tv": token_version,
        "type": TOKEN_TYPE_ACCESS,
        "exp": expire,
        "iat": datetime.now(UTC),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def create_refresh_token(subject: str, *, token_version: int = 0) -> str:
    """签发 refresh token：有效期更长，仅用于换发 access token。

    同样带 tv：否则登出后仍能拿旧 refresh token 换出新的 access token，等于没登出。
    """
    expire = datetime.now(UTC) + timedelta(days=settings.refresh_token_expire_days)
    payload: JwtPayload = {
        "sub": subject,
        "tv": token_version,
        "type": TOKEN_TYPE_REFRESH,
        "exp": expire,
        "iat": datetime.now(UTC),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def _fingerprint(token: str) -> str:
    """token 指纹（仅用于排查，不泄露完整内容）。"""
    return f"len={len(token)} head={token[:12]!r} tail={token[-6:]!r}"


def decode_token(token: str, *, expected_type: str) -> JwtPayload:
    """校验并解码 token；类型不匹配或过期统一抛 UnauthorizedError（HTTP 401）。"""
    try:
        payload: JwtPayload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
        )
    except jwt.PyJWTError as exc:  # 过期 / 签名错误 / 结构非法
        logger.warning("token 校验失败: %s | %s", exc.__class__.__name__, _fingerprint(token))
        raise UnauthorizedError("登录状态无效或已过期，请重新登录") from exc

    if payload.get("type") != expected_type:
        logger.warning("token 类型不匹配: %s | %s", payload.get("type"), _fingerprint(token))
        raise UnauthorizedError("token 类型不匹配")
    return payload


def assert_token_version(payload: JwtPayload, current_version: int) -> None:
    """校验 token 里的版本号与用户表当前版本一致；不一致说明该用户已登出。

    缺失 tv 按 0 处理：迁移前签发的存量 token 不至于在升级那一刻全部作废。
    """
    if int(payload.get("tv") or 0) != int(current_version):
        logger.warning("token 版本已失效: sub=%s", payload.get("sub"))
        raise UnauthorizedError("登录状态已失效，请重新登录")
