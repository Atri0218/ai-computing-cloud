"""计费 Schema。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal, get_args

from pydantic import Field

from app.schemas.common import AppBaseModel, ORMModel

# 枚举以 Literal 为唯一来源；已付口径是状态的子集，仍是普通元组
# 取值对齐设计文档 4.6：按时 / 按量 / 套餐
BillingType = Literal["hourly", "metered", "package"]
# 取值对齐设计文档 4.6：0 待支付 / 1 已支付 / 2 已结算
OrderStatus = Literal["unpaid", "paid", "settled"]
# 订单来源：后台补录（线下出账，待客户支付）/ 任务提交时自动出单并从余额预付
OrderSource = Literal["manual", "job_prepay"]

BILLING_TYPES: tuple[str, ...] = get_args(BillingType)
ORDER_STATUSES: tuple[str, ...] = get_args(OrderStatus)
ORDER_SOURCES: tuple[str, ...] = get_args(OrderSource)
PAID_STATUSES = ("paid", "settled")

# 订单状态机：待支付 → 已支付 → 已结算，单向推进，不可回退也不可按级跳过。
# 键必须与 ORDER_STATUSES 一一对应（tests/test_state_machine.py 有守卫），
# 否则将来加一个状态就会悄悄落到"无出边"，把正常流转也拒掉。
ORDER_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "unpaid": ("paid",),
    "paid": ("settled",),
    "settled": (),
}


class BillingOrderBase(AppBaseModel):
    customer_id: int
    job_id: int = Field(description="关联任务 ID（设计文档 4.6 要求 NOT NULL）")
    billing_type: BillingType = Field(description=f"计费方式：{'/'.join(BILLING_TYPES)}")
    unit_price: Decimal = Field(default=Decimal("0"), ge=0, description="单价（元/GPU·时）")
    total_amount: Decimal = Field(default=Decimal("0"), ge=0, description="订单总金额")
    status: OrderStatus = Field(default="unpaid", description=f"状态：{'/'.join(ORDER_STATUSES)}")


class BillingOrderCreate(BillingOrderBase):
    pass


class BillingOrderUpdate(AppBaseModel):
    """改订单与下单同一套状态字典：脏状态会让账单汇总把已付/未付算错。"""

    status: OrderStatus | None = None
    unit_price: Decimal | None = Field(default=None, ge=0)
    total_amount: Decimal | None = Field(default=None, ge=0)


class BillingOrderOut(ORMModel):
    id: int
    order_no: str
    customer_id: int
    job_id: int
    billing_type: str
    unit_price: Decimal
    total_amount: Decimal
    status: str
    source: str = Field(description=f"来源：{'/'.join(ORDER_SOURCES)}")
    created_at: datetime


class BillSummary(ORMModel):
    """账单汇总（计费中心首页）。"""

    total_amount: Decimal = Field(description="订单总额")
    paid_amount: Decimal = Field(description="已付金额（含已结算）")
    unpaid_amount: Decimal = Field(description="待付金额")
    order_count: int = Field(description="订单数")


class BillStatement(ORMModel):
    """账单行：订单 + 客户名 + 任务号 + 计费量，一次给全，前端不必再逐行反查。"""

    order_id: int
    order_no: str
    customer_id: int
    customer_name: str = Field(description="客户名称（t_user.real_name，缺失时回落登录名）")
    job_no: str
    job_type: str
    billing_type: str
    unit_price: Decimal
    usage_hours: Decimal = Field(description="计费时长（小时），套餐类为 0")
    total_amount: Decimal
    status: str
    period: date | None = Field(default=None, description="账期（取订单创建日期）")
    created_at: datetime


class BillStatementPage(ORMModel):
    """账单查询结果（设计文档 3.2：GET /billing/statements）。"""

    items: list[BillStatement] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    total_amount: Decimal = Field(default=Decimal("0"), description="本次筛选范围内金额合计")
    currency: str = Field(default="元", description="金额单位")


class ServicePlanOut(ORMModel):
    """算力服务套餐（t_service_plan，计费中心价目表）。"""

    id: int
    code: str
    name: str
    billing_type: str
    unit_price: Decimal
    description: str
    created_at: datetime


class ServicePlanCreate(AppBaseModel):
    """新建套餐：计费方式必须命中 ``BILLING_TYPES``，否则单价口径无处解释。"""

    code: str = Field(min_length=2, max_length=64, description="套餐编码，创建后不可改")
    name: str = Field(min_length=2, max_length=128)
    billing_type: BillingType = Field(description=f"计费方式：{'/'.join(BILLING_TYPES)}")
    unit_price: Decimal = Field(
        gt=0, le=Decimal("1000000"), description="单价（元），套餐价按整档计"
    )
    description: str = Field(min_length=2, max_length=255)


class ServicePlanUpdate(AppBaseModel):
    """改套餐：编码不提供（它是对外引用价目的自然键），单价与建套餐同一套量纲。"""

    name: str | None = Field(default=None, min_length=2, max_length=128)
    billing_type: BillingType | None = None
    unit_price: Decimal | None = Field(default=None, gt=0, le=Decimal("1000000"))
    description: str | None = Field(default=None, min_length=2, max_length=255)
