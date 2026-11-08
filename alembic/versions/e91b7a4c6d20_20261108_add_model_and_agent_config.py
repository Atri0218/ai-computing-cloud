"""add model service and agent config tables

Revision ID: e91b7a4c6d20
Revises: a31f9c7d2b10
Create Date: 2026-11-08 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e91b7a4c6d20"
down_revision: str | None = "a31f9c7d2b10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "t_model_service",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False, comment="稳定配置编码"),
        sa.Column(
            "provider_name",
            sa.String(length=64),
            nullable=False,
            comment="服务商名称，如通义千问",
        ),
        sa.Column("model_name", sa.String(length=128), nullable=False, comment="模型 ID"),
        sa.Column(
            "base_url",
            sa.String(length=255),
            nullable=False,
            comment="OpenAI 兼容接口基础地址",
        ),
        sa.Column("api_key_cipher", sa.Text(), nullable=False, comment="加密后的 API Key"),
        sa.Column(
            "is_default",
            sa.Boolean(),
            server_default="0",
            nullable=False,
            comment="是否默认模型",
        ),
        sa.Column(
            "enabled",
            sa.Boolean(),
            server_default="1",
            nullable=False,
            comment="是否启用",
        ),
        sa.Column(
            "last_test_status",
            sa.String(length=16),
            server_default="untested",
            nullable=False,
            comment="最近测试: untested/success/failed",
        ),
        sa.Column(
            "last_test_message",
            sa.String(length=512),
            nullable=True,
            comment="最近测试说明",
        ),
        sa.Column("last_test_at", sa.DateTime(), nullable=True, comment="最近测试时间"),
        sa.Column("created_by", sa.BigInteger(), nullable=True, comment="创建人 ID"),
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
        sa.ForeignKeyConstraint(["created_by"], ["t_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code"),
        comment="模型服务配置表",
    )
    op.create_index(
        "idx_model_service_default",
        "t_model_service",
        ["is_default"],
        unique=False,
    )
    op.create_index(
        "idx_model_service_enabled",
        "t_model_service",
        ["enabled"],
        unique=False,
    )

    op.create_table(
        "t_agent_config",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "agent_key",
            sa.String(length=32),
            nullable=False,
            comment="service/report/router",
        ),
        sa.Column("name", sa.String(length=128), nullable=False, comment="展示名称"),
        sa.Column("system_prompt", sa.Text(), nullable=False, comment="业务系统提示词"),
        sa.Column(
            "temperature",
            sa.Numeric(precision=3, scale=2),
            server_default="0.20",
            nullable=False,
            comment="模型温度 0.00-1.00",
        ),
        sa.Column(
            "knowledge_enabled",
            sa.Boolean(),
            server_default="1",
            nullable=False,
            comment="是否允许 Agent 调用 RAG 知识检索工具",
        ),
        sa.Column(
            "model_service_id",
            sa.BigInteger(),
            nullable=True,
            comment="指定模型服务；空值使用全局默认模型",
        ),
        sa.Column(
            "enabled",
            sa.Boolean(),
            server_default="1",
            nullable=False,
            comment="是否启用",
        ),
        sa.Column("updated_by", sa.BigInteger(), nullable=True, comment="最后修改人 ID"),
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
        sa.ForeignKeyConstraint(
            ["model_service_id"],
            ["t_model_service.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(["updated_by"], ["t_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("agent_key"),
        comment="业务 Agent 编排配置表",
    )


def downgrade() -> None:
    op.drop_table("t_agent_config")
    op.drop_index("idx_model_service_enabled", table_name="t_model_service")
    op.drop_index("idx_model_service_default", table_name="t_model_service")
    op.drop_table("t_model_service")
