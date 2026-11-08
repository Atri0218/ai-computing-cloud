"""Agent 编排配置 -> t_agent_config。"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import BigInteger, Boolean, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class AgentConfig(Base, TimestampMixin):
    """每个业务 Agent 的可编辑编排参数。

    架构和节点拓扑仍由代码固定，避免管理员拼出无法保证权限/预算的任意图。页面可编辑
    模型、系统提示词、温度和 RAG 开关，这些参数会被实际运行器读取。
    """

    __tablename__ = "t_agent_config"
    __table_args__ = {"comment": "业务 Agent 编排配置表"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    agent_key: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, comment="service/report/router"
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="展示名称")
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, comment="业务系统提示词")
    prompt_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
        comment="内置提示词版本；升级时用于安全替换过期的默认提示词",
    )
    temperature: Mapped[Decimal] = mapped_column(
        Numeric(3, 2),
        nullable=False,
        default=Decimal("0.20"),
        server_default="0.20",
        comment="模型温度 0.00-1.00",
    )
    knowledge_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="1",
        comment="是否允许 Agent 调用 RAG 知识检索工具",
    )
    model_service_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("t_model_service.id", ondelete="SET NULL"),
        nullable=True,
        comment="指定模型服务；空值使用全局默认模型",
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1", comment="是否启用"
    )
    updated_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("t_user.id", ondelete="SET NULL"),
        nullable=True,
        comment="最后修改人 ID",
    )
