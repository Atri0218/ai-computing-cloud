"""设备运行指标模型 -> t_device_metric。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class DeviceMetric(Base):
    """设备时序指标（利用率、温度、功耗等）。

    不继承 TimestampMixin：时序表数据量极大，冗余的 updated_at 没有业务意义。
    只保留设计文档 4.7 要求的两个时间列 —— collect_time（采集时间）与
    create_time（入库时间），并建复合索引（device_id + collect_time）。
    """

    __tablename__ = "t_device_metric"
    __table_args__ = (
        Index("idx_metric_device_time", "device_id", "collect_time"),
        Index("idx_metric_type", "metric_type"),
        {"comment": "设备运行指标表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    device_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("t_device.id", ondelete="CASCADE"), nullable=False, comment="设备 ID"
    )
    metric_type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="指标类型: cpu CPU/gpu GPU/memory 内存/temp 温度"
    )
    usage_rate: Mapped[Decimal] = mapped_column(
        Numeric(precision=10, scale=4), nullable=False, default=0, comment="使用率 %"
    )
    metric_value: Mapped[Decimal] = mapped_column(
        Numeric(precision=18, scale=4), nullable=False, default=0, comment="指标数值"
    )
    collect_time: Mapped[datetime] = mapped_column(DateTime, nullable=False, comment="采集时间")
    create_time: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False, comment="入库时间"
    )
