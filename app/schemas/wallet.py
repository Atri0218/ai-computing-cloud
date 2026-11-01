"""钱包 Schema：余额、流水、充值入参。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal, get_args

from pydantic import Field

from app.schemas.billing import BillingOrderOut
from app.schemas.common import AppBaseModel, ORMModel

# 取值对齐 t_wallet_transaction.kind：recharge 充值入账 / pay 订单支付 / refund 提前结束退差额
WalletTxnKind = Literal["recharge", "pay", "refund"]
WALLET_TXN_KINDS: tuple[str, ...] = get_args(WalletTxnKind)


class WalletOut(ORMModel):
    """钱包余额（客户只看得到自己的，见 customer_scope）。

    不暴露 ``updated_at``：它由 ``TimestampMixin`` 的 server-side ``onupdate`` 生成，
    UPDATE 之后这一列会被标记为过期，读取要再发一次 SELECT —— 在异步会话里
    提交后同步取属性会直接抛 MissingGreenlet。项目里其他出参同样只给 ``created_at``。
    """

    id: int
    customer_id: int
    balance: Decimal = Field(description="可用余额（元）")
    currency: str = Field(default="元", description="金额单位")
    created_at: datetime


class WalletTransactionOut(ORMModel):
    """钱包流水：金额变动逐笔留痕，前端不需要自己按余额差推算。"""

    id: int
    kind: WalletTxnKind = Field(description=f"类型：{'/'.join(WALLET_TXN_KINDS)}")
    amount: Decimal = Field(description="本笔金额（元，正数；方向看 kind）")
    balance_after: Decimal = Field(description="本笔后的余额（元）")
    order_id: int | None = Field(default=None, description="关联订单 ID，充值为空")
    order_no: str | None = Field(default=None, description="关联订单号（便于对账，可空）")
    remark: str
    created_at: datetime


class WalletRechargeIn(AppBaseModel):
    """充值入参。

    金额上限 100 万：这是"系统内模拟入账"的额度闸门，不是风控。真正的支付网关接入后
    这个上限应该由渠道与合约决定，届时把这条挪到配置里。
    """

    amount: Decimal = Field(gt=0, le=Decimal("1000000"), description="充值金额（元）")
    customer_id: int | None = Field(
        default=None,
        description="代客入账时的客户 ID；客户角色填了也会被强制改成本人",
    )
    remark: str = Field(default="线上充值", min_length=2, max_length=255)


class WalletPaymentOut(AppBaseModel):
    """支付结果：扣了多少钱、还剩多少钱，顺带把付完的订单回给前端。

    带 ``order`` 是为了让订单页付完款就地刷那一行，不必再拉一次列表——
    列表分页条件下"这条还该不该显示"本来就是前端说不清的事。
    """

    order_id: int
    order_no: str
    amount: Decimal = Field(description="本次扣款金额（元）")
    balance_after: Decimal = Field(description="扣款后余额（元）")
    order: BillingOrderOut
