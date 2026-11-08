"""模型服务配置 -> t_model_service。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class ModelService(Base, TimestampMixin):
    """模型供应商连接配置。

    页面只读取密钥状态，不读取或回显密钥原文。``api_key_cipher`` 使用由项目密钥派生的
    Fernet 对称密钥加密；解密只发生在测试连通性和构建 LLM 客户端时。
    """

    __tablename__ = "t_model_service"
    __table_args__ = (
        Index("idx_model_service_default", "is_default"),
        Index("idx_model_service_enabled", "enabled"),
        {"comment": "模型服务配置表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, comment="稳定配置编码"
    )
    provider_name: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="服务商名称，如通义千问"
    )
    model_name: Mapped[str] = mapped_column(String(128), nullable=False, comment="模型 ID")
    base_url: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="OpenAI 兼容接口基础地址"
    )
    api_key_cipher: Mapped[str] = mapped_column(Text, nullable=False, comment="加密后的 API Key")
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0", comment="是否默认模型"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1", comment="是否启用"
    )
    last_test_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="untested",
        server_default="untested",
        comment="最近测试: untested/success/failed",
    )
    last_test_message: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="最近测试说明"
    )
    last_test_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="最近测试时间"
    )
    created_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("t_user.id", ondelete="SET NULL"),
        nullable=True,
        comment="创建人 ID",
    )
