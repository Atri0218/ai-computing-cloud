"""add agent run and step tables

Revision ID: a31f9c7d2b10
Revises: c4f8a1d7b2e5
Create Date: 2026-11-08 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a31f9c7d2b10"
down_revision: str | None = "c4f8a1d7b2e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "t_agent_run",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False, comment="发起用户 ID"),
        sa.Column(
            "agent_key",
            sa.String(length=32),
            nullable=False,
            comment="Agent 标识: service/react/report/router",
        ),
        sa.Column(
            "architecture",
            sa.String(length=32),
            nullable=False,
            comment="架构: react/plan_execute/router_skill",
        ),
        sa.Column("question", sa.Text(), nullable=False, comment="用户原始问题"),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default="running",
            nullable=False,
            comment="状态: running/succeeded/failed/stopped",
        ),
        sa.Column(
            "route_skill",
            sa.String(length=64),
            nullable=True,
            comment="Router 选择或被规划器绑定的 Skill",
        ),
        sa.Column("plan", sa.JSON(), nullable=True, comment="Planner 输出的结构化计划"),
        sa.Column("final_answer", sa.Text(), nullable=True, comment="最终答复"),
        sa.Column("citations", sa.JSON(), nullable=True, comment="RAG 工具返回的出处快照"),
        sa.Column(
            "trace_id",
            sa.String(length=64),
            nullable=True,
            comment="LangSmith / 本地关联 Trace ID",
        ),
        sa.Column(
            "tool_call_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="实际工具调用次数",
        ),
        sa.Column(
            "replan_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="重新规划次数",
        ),
        sa.Column(
            "stop_reason",
            sa.String(length=32),
            nullable=True,
            comment="完成/工具上限/失败/信息不足",
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True, comment="稳定错误码"),
        sa.Column(
            "error_message",
            sa.String(length=512),
            nullable=True,
            comment="可向用户展示的错误说明",
        ),
        sa.Column("started_at", sa.DateTime(), nullable=False, comment="开始时间"),
        sa.Column("finished_at", sa.DateTime(), nullable=True, comment="结束时间"),
        sa.Column(
            "trace_enabled",
            sa.Boolean(),
            server_default="0",
            nullable=False,
            comment="本次是否向 LangSmith 上报",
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
        sa.ForeignKeyConstraint(["user_id"], ["t_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        comment="Agent 运行主记录",
    )
    op.create_index(
        "idx_agent_run_user_created",
        "t_agent_run",
        ["user_id", "created_at"],
        unique=False,
    )
    op.create_index("idx_agent_run_trace", "t_agent_run", ["trace_id"], unique=False)

    op.create_table(
        "t_agent_step",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False, comment="所属运行 ID"),
        sa.Column("seq", sa.Integer(), nullable=False, comment="运行内递增序号"),
        sa.Column(
            "kind",
            sa.String(length=32),
            nullable=False,
            comment="事件: route/plan/tool_call/tool_result/replan/final/error",
        ),
        sa.Column(
            "node",
            sa.String(length=64),
            nullable=True,
            comment="LangGraph 节点或其他编排节点",
        ),
        sa.Column("tool_name", sa.String(length=96), nullable=True, comment="工具名"),
        sa.Column("arguments", sa.JSON(), nullable=True, comment="模型生成的工具参数（已脱敏）"),
        sa.Column("result", sa.JSON(), nullable=True, comment="工具结果摘要（已脱敏）"),
        sa.Column(
            "success",
            sa.Boolean(),
            nullable=True,
            comment="本次动作是否成功",
        ),
        sa.Column("elapsed_ms", sa.Integer(), nullable=True, comment="耗时"),
        sa.Column("error_code", sa.String(length=64), nullable=True, comment="错误码"),
        sa.Column(
            "error_message",
            sa.String(length=512),
            nullable=True,
            comment="错误说明",
        ),
        sa.Column("detail", sa.Text(), nullable=True, comment="简短可观察说明"),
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
        sa.ForeignKeyConstraint(["run_id"], ["t_agent_run.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "seq", name="uk_agent_step_run_seq"),
        comment="Agent 执行步骤记录",
    )
    op.create_index("idx_agent_step_run", "t_agent_step", ["run_id", "seq"], unique=False)


def downgrade() -> None:
    op.drop_index("idx_agent_step_run", table_name="t_agent_step")
    op.drop_table("t_agent_step")
    op.drop_index("idx_agent_run_trace", table_name="t_agent_run")
    op.drop_index("idx_agent_run_user_created", table_name="t_agent_run")
    op.drop_table("t_agent_run")
