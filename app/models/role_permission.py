"""角色权限矩阵模型 -> t_role_permission。"""

from __future__ import annotations

from sqlalchemy import BigInteger, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class RolePermission(Base, TimestampMixin):
    """一行 = "某个角色拥有某个权限码"。

    为什么拆成行而不是一行存 JSON 数组：鉴权要问的是"这个码给了哪些角色"，
    行式存储让它是一条能走索引的 SELECT，而 JSON 列每次都得把四个角色的整份
    矩阵读回来再在应用里拆。勾选一次改一个角色，也是按 role 删一遍再插一遍，
    不会牵连别的角色。

    权限码本身仍然来自代码里的常量（``app/services/rbac.py``）：这张表只决定
    "哪个码给哪个角色"，不能凭空造出一个没有接口对应的码。
    """

    __tablename__ = "t_role_permission"
    __table_args__ = (
        UniqueConstraint("role", "code", name="uq_role_permission_role_code"),
        # 鉴权按码取角色、编辑按角色取码，两个方向的查询各配一条索引
        Index("idx_role_permission_code", "code"),
        Index("idx_role_permission_role", "role"),
        {"comment": "角色权限矩阵表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    role: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="角色: admin 平台管理员/operator 运维/scheduler 调度员/customer 客户",
    )
    code: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="权限码，取值须是代码常量里登记过的码"
    )
