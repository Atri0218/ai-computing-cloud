"""Agent 可观察步骤 -> t_agent_step。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class AgentStep(Base, TimestampMixin):
    """一次模型决策、工具调用或工具观察的审计快照。

    ``kind`` 限定在 route/plan/tool_call/tool_result/replan/final/error 等可观察事件，
    不存“模型正在心里想什么”。参数和结果在上层先脱敏，禁止把 JWT、API Key 写进来。
    """

    __tablename__ = "t_agent_step"
    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="uk_agent_step_run_seq"),
        Index("idx_agent_step_run", "run_id", "seq"),
        {"comment": "Agent 执行步骤记录"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_agent_run.id", ondelete="CASCADE"),
        nullable=False,
        comment="所属运行 ID",
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False, comment="运行内递增序号")
    kind: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="事件: route/plan/tool_call/tool_result/replan/final/error",
    )
    node: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="LangGraph 节点或其他编排节点"
    )
    tool_name: Mapped[str | None] = mapped_column(String(96), nullable=True, comment="工具名")
    arguments: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="模型生成的工具参数（已脱敏）"
    )
    result: Mapped[dict[str, Any] | list[Any] | str | None] = mapped_column(
        JSON, nullable=True, comment="工具结果摘要（已脱敏）"
    )
    success: Mapped[bool | None] = mapped_column(Boolean, nullable=True, comment="本次动作是否成功")
    elapsed_ms: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="耗时")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="错误码")
    error_message: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="错误说明"
    )
    detail: Mapped[str | None] = mapped_column(Text, nullable=True, comment="简短可观察说明")
