"""Agent 运行主记录 -> t_agent_run。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class AgentRun(Base, TimestampMixin):
    """一次 Agent 任务的最终状态与本地审计摘要。

    这里不保存模型内部思维链。``plan``、``route_skill`` 和执行步骤只记录可观察的决策
    产物，例如模型选择了哪个 Skill、生成了哪些工具参数，足以支持现场答辩和故障排查。
    """

    __tablename__ = "t_agent_run"
    __table_args__ = (
        Index("idx_agent_run_user_created", "user_id", "created_at"),
        Index("idx_agent_run_trace", "trace_id"),
        {"comment": "Agent 运行主记录"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_user.id", ondelete="CASCADE"),
        nullable=False,
        comment="发起用户 ID",
    )
    agent_key: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="Agent 标识: service/react/report/router"
    )
    architecture: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="架构: react/plan_execute/router_skill"
    )
    question: Mapped[str] = mapped_column(Text, nullable=False, comment="用户原始问题")
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="running",
        server_default="running",
        comment="状态: running/succeeded/failed/stopped",
    )
    route_skill: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="Router 选择或被规划器绑定的 Skill"
    )
    plan: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True, comment="Planner 输出的结构化计划"
    )
    final_answer: Mapped[str | None] = mapped_column(Text, nullable=True, comment="最终答复")
    citations: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON, nullable=True, comment="RAG 工具返回的出处快照"
    )
    trace_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="LangSmith / 本地关联 Trace ID"
    )
    tool_call_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="实际工具调用次数"
    )
    replan_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="重新规划次数"
    )
    stop_reason: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="完成/工具上限/失败/信息不足"
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="稳定错误码")
    error_message: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="可向用户展示的错误说明"
    )
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="开始时间")
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="结束时间"
    )
    trace_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="0",
        comment="本次是否向 LangSmith 上报",
    )
