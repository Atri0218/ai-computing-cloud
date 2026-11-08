"""add agent action confirmation ledger

Revision ID: f3a1b7c92026
Revises: e91b7a4c6d20
Create Date: 2026-11-08 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f3a1b7c92026"
down_revision: str | None = "e91b7a4c6d20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "t_agent_action",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("action_no", sa.String(length=64), nullable=False, comment="可展示的处置单号"),
        sa.Column("agent_key", sa.String(length=32), nullable=False, comment="发起动作的 Agent"),
        sa.Column("skill_key", sa.String(length=64), nullable=True, comment="Router Skill"),
        sa.Column(
            "action_type",
            sa.String(length=64),
            nullable=False,
            comment="业务动作类型",
        ),
        sa.Column("target_type", sa.String(length=32), nullable=False, comment="目标实体类型"),
        sa.Column("target_id", sa.BigInteger(), nullable=True, comment="目标实体 ID"),
        sa.Column("target_ref", sa.String(length=128), nullable=False, comment="目标业务编号"),
        sa.Column("summary", sa.String(length=255), nullable=False, comment="动作摘要"),
        sa.Column("reason", sa.Text(), nullable=False, comment="模型给出的业务理由"),
        sa.Column("payload", sa.JSON(), nullable=False, comment="动作参数快照"),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default="pending_confirmation",
            nullable=False,
            comment="待确认/执行中/已提交/成功/驳回/失败/过期",
        ),
        sa.Column("requested_by", sa.BigInteger(), nullable=False, comment="发起用户 ID"),
        sa.Column("confirmed_by", sa.BigInteger(), nullable=True, comment="确认用户 ID"),
        sa.Column("trace_id", sa.String(length=64), nullable=True, comment="Agent Trace ID"),
        sa.Column(
            "confirmation_expires_at",
            sa.DateTime(),
            nullable=False,
            comment="确认截止时间",
        ),
        sa.Column("confirmed_at", sa.DateTime(), nullable=True, comment="确认时间"),
        sa.Column("executed_at", sa.DateTime(), nullable=True, comment="执行完成时间"),
        sa.Column("result", sa.JSON(), nullable=True, comment="真实执行结果"),
        sa.Column("verification", sa.JSON(), nullable=True, comment="执行后验证结果"),
        sa.Column("error_message", sa.String(length=512), nullable=True, comment="失败原因"),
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
        sa.ForeignKeyConstraint(["confirmed_by"], ["t_user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["requested_by"], ["t_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("action_no"),
        comment="Agent 待确认动作与业务处置单",
    )
    op.create_index(
        "idx_agent_action_requester_status",
        "t_agent_action",
        ["requested_by", "status"],
        unique=False,
    )
    op.create_index(
        "idx_agent_action_trace",
        "t_agent_action",
        ["trace_id"],
        unique=False,
    )
    op.create_index(
        "idx_agent_action_target",
        "t_agent_action",
        ["target_type", "target_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_agent_action_target", table_name="t_agent_action")
    op.drop_index("idx_agent_action_trace", table_name="t_agent_action")
    op.drop_index("idx_agent_action_requester_status", table_name="t_agent_action")
    op.drop_table("t_agent_action")
