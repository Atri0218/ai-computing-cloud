"""用户（含客户、运营人员）模型 -> t_user。"""

from __future__ import annotations

from sqlalchemy import BigInteger, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class User(Base, TimestampMixin):
    """平台用户。客户中心的“客户”也复用本表，通过 role 区分。"""

    __tablename__ = "t_user"
    __table_args__ = (
        Index("idx_user_org", "org_id"),
        Index("idx_user_role_status", "role", "status"),
        {"comment": "用户表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, comment="登录名")
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False, comment="Argon2 哈希")
    real_name: Mapped[str | None] = mapped_column(String(64), comment="姓名")
    role: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="customer",
        comment="角色: admin 管理员/operator 运维/scheduler 调度员/customer 客户",
    )
    org_id: Mapped[int | None] = mapped_column(BigInteger, comment="所属机构 ID")
    phone: Mapped[str | None] = mapped_column(String(20), comment="手机号")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="enabled", comment="状态: enabled/disabled"
    )
    # 登出时自增：token 里带签发时的版本号，校验时与本字段不符即失效。
    # 选它而不是 jti 黑名单表：黑名单要处理“过期条目清理”，否则表会无界增长。
    token_version: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default="0", comment="token 版本号，登出即失效旧 token"
    )
