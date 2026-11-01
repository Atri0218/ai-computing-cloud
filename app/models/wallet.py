"""客户钱包模型 -> t_wallet。

设计文档 4.x 的 11 张表里没有钱包，这是"客户自助支付"落地的最小新增：
余额是平台内可对账的资金口径，不放 `t_user`（用户表是身份数据，掺进钱会让
建号/改号路径都要考虑并发扣款），也不靠 `t_billing_order.status` 反推
（订单只说明"这张单收没收到钱"，说明不了"还能花多少"）。
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import BigInteger, ForeignKey, Numeric
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class Wallet(Base, TimestampMixin):
    """一个客户一个钱包：余额以「元」计，Numeric(18,4) 由基类的 Decimal 映射给出。"""

    __tablename__ = "t_wallet"
    __table_args__ = {"comment": "客户钱包表（余额，元）"}

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_user.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
        comment="客户 ID（一人一户）",
    )
    balance: Mapped[Decimal] = mapped_column(
        Numeric(precision=18, scale=4), nullable=False, default=0, comment="可用余额（元）"
    )
