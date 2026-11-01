"""运行告警模型 -> t_alert。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Alert(Base):
    """设备运行告警，含处理人（handler_id）与处理状态流转。

    不声明 device 关系：告警出参需要的编码由服务层按整页 device_id 一次批查补齐
    （DeviceRepository.code_map），比 ``lazy="selectin"`` 好在统计/计数那些不读设备的
    查询不会被拖上一次 t_device。

    不继承 TimestampMixin：设计文档 4.8 只给了 created_at 一列，没有 updated_at，
    处理时间已经由 alert_time + 状态流转表达，冗余列会让表结构与文档对不上。
    """

    __tablename__ = "t_alert"
    __table_args__ = (
        Index("idx_alert_device", "device_id"),
        Index("idx_alert_status_level", "status", "level"),
        Index("idx_alert_time", "alert_time"),
        {"comment": "运行告警表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    device_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("t_device.id", ondelete="CASCADE"), nullable=False, comment="设备 ID"
    )
    alert_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="告警类型: temp 过温/load 高负载/offline 宕机/network 网络异常",
    )
    level: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="warning",
        comment="级别: info 提示/warning 一般/critical 严重",
    )
    content: Mapped[str] = mapped_column(String(512), nullable=False, comment="告警内容")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", comment="状态: open 未处理/resolved 已处理"
    )
    handler_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("t_user.id", ondelete="SET NULL"), comment="处理人 ID"
    )
    alert_time: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="告警发生时间")
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=func.now(),
        nullable=False,
        comment="创建时间",
    )
