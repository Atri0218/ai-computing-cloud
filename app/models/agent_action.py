"""Agent 待确认动作与业务处置单 -> t_agent_action。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class AgentAction(Base, TimestampMixin):
    """Agent 提议的可审计业务动作。

    模型只能创建 ``pending_confirmation`` 记录，不能在一次自然语言调用中直接修改
    任务或告警。用户通过独立确认接口提交动作后，服务层再次校验角色、目标和状态，
    执行真实业务操作并把验证结果写回本表。
    """

    __tablename__ = "t_agent_action"
    __table_args__ = (
        Index("idx_agent_action_requester_status", "requested_by", "status"),
        Index("idx_agent_action_trace", "trace_id"),
        Index("idx_agent_action_target", "target_type", "target_id"),
        {"comment": "Agent 待确认动作与业务处置单"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    action_no: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, comment="可展示的处置单号"
    )
    agent_key: Mapped[str] = mapped_column(String(32), nullable=False, comment="发起动作的 Agent")
    skill_key: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="Router Skill")
    action_type: Mapped[str] = mapped_column(String(64), nullable=False, comment="业务动作类型")
    target_type: Mapped[str] = mapped_column(String(32), nullable=False, comment="目标实体类型")
    target_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="目标实体 ID")
    target_ref: Mapped[str] = mapped_column(String(128), nullable=False, comment="目标业务编号")
    summary: Mapped[str] = mapped_column(String(255), nullable=False, comment="动作摘要")
    reason: Mapped[str] = mapped_column(Text, nullable=False, comment="模型给出的业务理由")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, comment="动作参数快照")
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending_confirmation",
        server_default="pending_confirmation",
        comment="待确认/执行中/已提交/成功/驳回/失败/过期",
    )
    requested_by: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_user.id", ondelete="CASCADE"),
        nullable=False,
        comment="发起用户 ID",
    )
    confirmed_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("t_user.id", ondelete="SET NULL"),
        nullable=True,
        comment="确认用户 ID",
    )
    trace_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="Agent Trace ID"
    )
    confirmation_expires_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, comment="确认截止时间"
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="确认时间"
    )
    executed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="执行完成时间"
    )
    result: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="真实执行结果"
    )
    verification: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="执行后验证结果"
    )
    error_message: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="失败原因"
    )
