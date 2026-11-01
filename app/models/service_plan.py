"""算力服务套餐模型 -> t_service_plan。"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import BigInteger, Index, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class ServicePlan(Base, TimestampMixin):
    """算力服务套餐：计费中心对外公示的价目，管理员可增改删。

    订单表不引用本表（``t_billing_order`` 只存 ``billing_type`` + ``unit_price`` 快照），
    所以改价不会影响历史账单，删套餐也不会牵连已出的订单。
    """

    __tablename__ = "t_service_plan"
    __table_args__ = (
        Index("idx_plan_billing_type", "billing_type"),
        {"comment": "算力服务套餐表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, comment="套餐编码")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="套餐名称")
    billing_type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="计费方式: hourly 按时/metered 按量/package 套餐"
    )
    unit_price: Mapped[Decimal] = mapped_column(
        Numeric(precision=18, scale=4), nullable=False, default=0, comment="单价（元）"
    )
    description: Mapped[str] = mapped_column(String(255), nullable=False, comment="套餐说明")
