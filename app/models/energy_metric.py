"""能效指标模型 -> t_energy_metric。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import BigInteger, Date, DateTime, Index, Numeric, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class EnergyMetric(Base):
    """数据中心能效日指标：IT 能耗、制冷能耗、PUE、碳排。

    不继承 TimestampMixin：设计文档 4.5 的入库时间列就叫 ``create_time``，
    与 t_device_metric 同一口径，沿用 mixin 会变成 created_at。
    updated_at 是既有库里已存在的额外列（与 t_device/t_resource_pool 等表一样超出文档），
    保留声明以免 alembic 报漂移，不删列以免丢数据。
    """

    __tablename__ = "t_energy_metric"
    __table_args__ = (
        Index("idx_energy_date", "record_date", unique=True),  # 一天一条，便于趋势查询
        {"comment": "能效指标表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    record_date: Mapped[date] = mapped_column(Date, nullable=False, comment="统计日期")
    it_energy: Mapped[Decimal] = mapped_column(
        Numeric(precision=18, scale=4), nullable=False, default=0, comment="IT 能耗 kWh"
    )
    cooling_energy: Mapped[Decimal] = mapped_column(
        Numeric(precision=18, scale=4), nullable=False, default=0, comment="制冷能耗 kWh"
    )
    total_energy: Mapped[Decimal] = mapped_column(
        Numeric(precision=18, scale=4), nullable=False, default=0, comment="总能耗 kWh"
    )
    pue: Mapped[Decimal] = mapped_column(
        Numeric(precision=10, scale=4), nullable=False, default=0, comment="PUE = 总能耗 / IT 能耗"
    )
    carbon_emission: Mapped[Decimal] = mapped_column(
        Numeric(precision=18, scale=4), nullable=False, default=0, comment="碳排放 kgCO2e"
    )
    create_time: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False, comment="入库时间"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
        comment="更新时间",
    )
