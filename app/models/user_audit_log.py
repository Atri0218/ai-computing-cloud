"""用户行为审计日志 -> t_user_audit_log。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class UserAuditLog(Base):
    """追加式用户行为审计。

    只记录可观察请求结果、用户/角色快照和关键业务差异，不保存 Token、密码或完整请求体。
    """

    __tablename__ = "t_user_audit_log"
    __table_args__ = (
        Index("idx_audit_user_time", "user_id", "created_at"),
        Index("idx_audit_module_action_time", "module", "action", "created_at"),
        Index("idx_audit_request", "request_id"),
        Index("idx_audit_trace", "trace_id"),
        Index("idx_audit_resource", "resource_type", "resource_id"),
        {"comment": "用户行为审计日志"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="请求关联 ID")
    trace_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="Agent Trace ID"
    )
    user_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("t_user.id", ondelete="SET NULL"),
        nullable=True,
        comment="操作用户 ID",
    )
    username: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="用户名快照")
    role: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="角色快照")
    org_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="机构 ID 快照")
    module: Mapped[str] = mapped_column(String(64), nullable=False, comment="业务模块")
    action: Mapped[str] = mapped_column(String(96), nullable=False, comment="稳定动作编码")
    resource_type: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="资源类型")
    resource_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="资源 ID")
    resource_no: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="业务编号")
    method: Mapped[str] = mapped_column(String(16), nullable=False, comment="HTTP 方法")
    path: Mapped[str] = mapped_column(String(512), nullable=False, comment="请求路径")
    status_code: Mapped[int] = mapped_column(Integer, nullable=False, comment="HTTP 状态码")
    business_code: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="业务码")
    success: Mapped[bool] = mapped_column(Boolean, nullable=False, comment="是否成功")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, comment="请求耗时毫秒")
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="客户端 IP")
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="客户端 UA")
    summary: Mapped[str] = mapped_column(String(512), nullable=False, comment="操作摘要")
    before_data: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="变更前关键字段"
    )
    after_data: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment="变更后关键字段"
    )
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(
        "metadata", JSON, nullable=True, comment="扩展元数据"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False, comment="创建时间"
    )
