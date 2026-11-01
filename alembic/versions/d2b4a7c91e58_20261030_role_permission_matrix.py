"""role permission matrix

Revision ID: d2b4a7c91e58
Revises: 9e743fb502be
Create Date: 2026-10-30 15:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d2b4a7c91e58"
down_revision: str | None = "9e743fb502be"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 播种内容 = 迁移当时 app/services/rbac.py 的 DEFAULT_PERMISSION_ROLES。
# 这里是**冻结的快照**，不是导入那份常量：迁移一旦被别人跑过就属于历史，常量之后
# 加了新码也不该回头改这条已发布的迁移——新码由之后的迁移或角色管理页负责授权。
DEFAULT_MATRIX: dict[str, tuple[str, ...]] = {
    "device:view": ("admin", "operator", "scheduler"),
    "device:manage": ("admin", "operator"),
    "pool:view": ("admin", "operator", "scheduler", "customer"),
    "pool:manage": ("admin", "operator"),
    "job:submit": ("admin", "scheduler", "customer"),
    "job:view": ("admin", "operator", "scheduler", "customer"),
    "job:manage": ("admin", "operator", "scheduler"),
    "energy:view": ("admin", "operator"),
    "energy:manage": ("admin",),
    "billing:view": ("admin", "operator", "customer"),
    "billing:manage": ("admin", "operator"),
    "billing:pay": ("admin", "operator", "customer"),
    "alert:view": ("admin", "operator", "scheduler"),
    "alert:handle": ("admin", "operator"),
    "alert:report": ("admin", "operator", "scheduler", "customer"),
    "system:user:manage": ("admin",),
    "customer:read": ("admin", "operator", "scheduler"),
    "dashboard:view": ("admin", "operator", "scheduler", "customer"),
    "kb:view": ("admin", "operator", "scheduler"),
    "kb:manage": ("admin", "operator"),
    "chat:use": ("admin", "operator", "scheduler", "customer"),
}


def upgrade() -> None:
    op.create_table(
        "t_role_permission",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "role",
            sa.String(length=16),
            nullable=False,
            comment="角色: admin 平台管理员/operator 运维/scheduler 调度员/customer 客户",
        ),
        sa.Column(
            "code",
            sa.String(length=64),
            nullable=False,
            comment="权限码，取值须是代码常量里登记过的码",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
            comment="更新时间",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("role", "code", name="uq_role_permission_role_code"),
        comment="角色权限矩阵表",
    )
    op.create_index("idx_role_permission_code", "t_role_permission", ["code"])
    op.create_index("idx_role_permission_role", "t_role_permission", ["role"])

    # 只声明 role/code 两列：created_at/updated_at 交给上面的 server_default
    grants = sa.table(
        "t_role_permission",
        sa.column("role", sa.String),
        sa.column("code", sa.String),
    )
    op.bulk_insert(
        grants,
        [
            {"role": role, "code": code}
            for code, roles in DEFAULT_MATRIX.items()
            for role in roles
        ],
    )


def downgrade() -> None:
    op.drop_index("idx_role_permission_role", table_name="t_role_permission")
    op.drop_index("idx_role_permission_code", table_name="t_role_permission")
    op.drop_table("t_role_permission")
