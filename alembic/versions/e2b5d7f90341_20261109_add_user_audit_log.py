"""add user audit log

Revision ID: e2b5d7f90341
Revises: d1f4a6b8e032
Create Date: 2026-11-09 19:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e2b5d7f90341"
down_revision: str | None = "d1f4a6b8e032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "t_user_audit_log",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False, comment="请求关联 ID"),
        sa.Column("trace_id", sa.String(length=64), nullable=True, comment="Agent Trace ID"),
        sa.Column("user_id", sa.BigInteger(), nullable=True, comment="操作用户 ID"),
        sa.Column("username", sa.String(length=64), nullable=True, comment="用户名快照"),
        sa.Column("role", sa.String(length=32), nullable=True, comment="角色快照"),
        sa.Column("org_id", sa.BigInteger(), nullable=True, comment="机构 ID 快照"),
        sa.Column("module", sa.String(length=64), nullable=False, comment="业务模块"),
        sa.Column("action", sa.String(length=96), nullable=False, comment="稳定动作编码"),
        sa.Column("resource_type", sa.String(length=64), nullable=True, comment="资源类型"),
        sa.Column("resource_id", sa.BigInteger(), nullable=True, comment="资源 ID"),
        sa.Column("resource_no", sa.String(length=128), nullable=True, comment="业务编号"),
        sa.Column("method", sa.String(length=16), nullable=False, comment="HTTP 方法"),
        sa.Column("path", sa.String(length=512), nullable=False, comment="请求路径"),
        sa.Column("status_code", sa.Integer(), nullable=False, comment="HTTP 状态码"),
        sa.Column("business_code", sa.Integer(), nullable=True, comment="业务码"),
        sa.Column("success", sa.Boolean(), nullable=False, comment="是否成功"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, comment="请求耗时毫秒"),
        sa.Column("ip_address", sa.String(length=64), nullable=True, comment="客户端 IP"),
        sa.Column("user_agent", sa.String(length=512), nullable=True, comment="客户端 UA"),
        sa.Column("summary", sa.String(length=512), nullable=False, comment="操作摘要"),
        sa.Column("before_data", sa.JSON(), nullable=True, comment="变更前关键字段"),
        sa.Column("after_data", sa.JSON(), nullable=True, comment="变更后关键字段"),
        sa.Column("metadata", sa.JSON(), nullable=True, comment="扩展元数据"),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["t_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        comment="用户行为审计日志",
    )
    op.create_index(
        "idx_audit_user_time",
        "t_user_audit_log",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "idx_audit_module_action_time",
        "t_user_audit_log",
        ["module", "action", "created_at"],
        unique=False,
    )
    op.create_index("idx_audit_request", "t_user_audit_log", ["request_id"], unique=False)
    op.create_index("idx_audit_trace", "t_user_audit_log", ["trace_id"], unique=False)
    op.create_index(
        "idx_audit_resource",
        "t_user_audit_log",
        ["resource_type", "resource_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_audit_resource", table_name="t_user_audit_log")
    op.drop_index("idx_audit_trace", table_name="t_user_audit_log")
    op.drop_index("idx_audit_request", table_name="t_user_audit_log")
    op.drop_index("idx_audit_module_action_time", table_name="t_user_audit_log")
    op.drop_index("idx_audit_user_time", table_name="t_user_audit_log")
    op.drop_table("t_user_audit_log")
