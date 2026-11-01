"""钱包流水模型 -> t_wallet_transaction。

只改 `t_wallet.balance` 是不够的：钱的事必须能逐笔回放。每笔变动都留下
变动后的余额（``balance_after``），对账时不必从开账重算，也能立刻看出
"哪一笔把余额扣成负数/扣多了"。
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import BigInteger, ForeignKey, Index, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin

# 流水类型取值见 app/schemas/wallet.py 的 WalletTxnKind（Literal 是唯一来源）：
# 方向由类型决定，金额一律存正数——带符号的金额会让"这笔是收还是付"
# 依赖读代码的人猜。


class WalletTransaction(Base, TimestampMixin):
    """钱包流水：与 t_wallet 同事务写入，余额与流水不同步就是记账事故。"""

    __tablename__ = "t_wallet_transaction"
    __table_args__ = (
        Index("idx_wallet_txn_wallet", "wallet_id"),
        Index("idx_wallet_txn_order", "order_id"),
        {"comment": "钱包流水表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    wallet_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_wallet.id", ondelete="RESTRICT"),
        nullable=False,
        comment="钱包 ID",
    )
    kind: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        comment="类型: recharge 充值/pay 支付订单/refund 退差额",
    )
    amount: Mapped[Decimal] = mapped_column(
        Numeric(precision=18, scale=4), nullable=False, default=0, comment="本笔金额（元，正数）"
    )
    balance_after: Mapped[Decimal] = mapped_column(
        Numeric(precision=18, scale=4), nullable=False, default=0, comment="本笔后的余额（元）"
    )
    order_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("t_billing_order.id", ondelete="RESTRICT"),
        nullable=True,
        comment="关联订单 ID（充值为空）",
    )
    remark: Mapped[str] = mapped_column(String(255), nullable=False, default="", comment="备注")
