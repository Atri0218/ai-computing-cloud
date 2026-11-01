"""算力服务订单模型 -> t_billing_order。"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import BigInteger, ForeignKey, Index, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class BillingOrder(Base, TimestampMixin):
    """算力服务订单：按量/包月等计费方式生成，是账单明细的来源。

    不声明 job 关系：账单查询按 job_id 批量反查任务（见 BillingService.statements），
    比每行订单急切预加载一次 t_compute_job（还会级联资源池）更省。
    """

    __tablename__ = "t_billing_order"
    __table_args__ = (
        Index("idx_order_customer", "customer_id"),
        Index("idx_order_job", "job_id"),
        Index("idx_order_status", "status"),
        {"comment": "算力服务订单表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, comment="订单号")
    customer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("t_user.id", ondelete="RESTRICT"), nullable=False, comment="客户 ID"
    )
    job_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_compute_job.id", ondelete="RESTRICT"),
        nullable=False,
        comment="关联任务 ID",
    )
    billing_type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="计费方式: hourly 按时/metered 按量/package 套餐"
    )
    unit_price: Mapped[Decimal] = mapped_column(
        Numeric(precision=18, scale=4), nullable=False, default=0, comment="单价（元/GPU·时）"
    )
    total_amount: Mapped[Decimal] = mapped_column(
        Numeric(precision=18, scale=4), nullable=False, default=0, comment="订单总金额（元）"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="unpaid",
        comment="状态: unpaid 待支付/paid 已支付/settled 已结算",
    )
    source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="manual",
        server_default="manual",
        comment="来源: manual 后台补录/job_prepay 任务提交时自动出单并预付",
    )
