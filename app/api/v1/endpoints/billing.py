"""计费中心接口：服务套餐、订单管理、账单明细、客户钱包。"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    BillingServiceDep,
    CurrentUser,
    KeywordDep,
    PaginationDep,
    WalletServiceDep,
    assert_owner,
    customer_scope,
    require_permissions,
)
from app.core.response import UnifiedApiRoute
from app.exceptions import BusinessValidationError
from app.schemas.billing import (
    BillingOrderCreate,
    BillingOrderOut,
    BillingOrderUpdate,
    BillingType,
    BillStatementPage,
    BillSummary,
    OrderStatus,
    ServicePlanCreate,
    ServicePlanOut,
    ServicePlanUpdate,
)
from app.schemas.common import Page
from app.schemas.wallet import WalletOut, WalletPaymentOut, WalletRechargeIn, WalletTransactionOut

router = APIRouter(
    prefix="/billing",
    tags=["计费中心"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("billing:view"))],
)
manage_only = Depends(require_permissions("billing:manage"))
pay_only = Depends(require_permissions("billing:pay"))


def _wallet_target(user: CurrentUser, customer_id: int | None) -> int:
    """钱包读写的目标客户：客户角色永远是本人，后台角色必须显式指名。

    ``customer_scope`` 在这里返回 None 时不能当成"不限制"放过——那是全平台余额。
    """
    scope = customer_scope(user)
    if scope is not None:
        return scope
    if customer_id is None:
        raise BusinessValidationError("请指定 customer_id：后台角色查询/充值钱包需指名客户")
    return customer_id


@router.get("/plans", response_model=list[ServicePlanOut], summary="算力服务套餐")
async def list_plans(service: BillingServiceDep) -> list[ServicePlanOut]:
    return await service.list_plans()


@router.post(
    "/plans",
    response_model=ServicePlanOut,
    status_code=201,
    summary="新建套餐",
    dependencies=[manage_only],
)
async def create_plan(payload: ServicePlanCreate, service: BillingServiceDep) -> ServicePlanOut:
    """新增价目：编码是对外展示的自然键，建后不可改（见 PATCH 的 ``ServicePlanUpdate``）。

    新套餐只是上架价目，不会自动作用到任何订单——下单时的单价由请求体带入。
    """
    return await service.create_plan(payload)


@router.patch(
    "/plans/{plan_id}",
    response_model=ServicePlanOut,
    summary="修改套餐",
    dependencies=[manage_only],
)
async def update_plan(
    plan_id: int, payload: ServicePlanUpdate, service: BillingServiceDep
) -> ServicePlanOut:
    """改套餐名称/计费方式/单价/说明。

    改价只影响之后的下单报价：``t_billing_order`` 里存的是下单当时的单价快照，
    已出的账单不会因为价目被编辑而变。
    """
    return await service.update_plan(plan_id, payload)


@router.delete("/plans/{plan_id}", status_code=204, summary="删除套餐", dependencies=[manage_only])
async def delete_plan(plan_id: int, service: BillingServiceDep) -> None:
    """下架套餐：订单表不引用本表，所以删除不动历史账单，只让价目不再对外展示。"""
    await service.delete_plan(plan_id)


@router.get("/summary", response_model=BillSummary, summary="账单汇总")
async def summary(
    service: BillingServiceDep,
    user: CurrentUser,
    customer_id: int | None = Query(default=None),
) -> BillSummary:
    return await service.summary(customer_scope(user) or customer_id)


@router.get("/statements", response_model=BillStatementPage, summary="账单查询")
async def statements(
    pagination: PaginationDep,
    service: BillingServiceDep,
    user: CurrentUser,
    customer_id: int | None = Query(default=None),
    status: OrderStatus | None = Query(default=None, description="按订单状态过滤"),
    start: date | None = Query(default=None, description="账期起始（含）"),
    end: date | None = Query(default=None, description="账期截止（含）"),
    keyword: KeywordDep = None,
) -> BillStatementPage:
    """设计文档 3.2：GET /api/v1/billing/statements。

    返回可对账的账单行（客户名/任务号/计费时长/账期）并附带筛选区间内的金额合计。
    customer 角色由 ``customer_scope`` 强制锁定到本人，传别人的 ID 也查不到。
    """
    return await service.statements(
        pagination,
        customer_id=customer_scope(user) or customer_id,
        status=status,
        start=start,
        end=end,
        keyword=keyword,
    )


@router.get("/orders", response_model=Page[BillingOrderOut], summary="订单列表")
async def list_orders(
    pagination: PaginationDep,
    service: BillingServiceDep,
    user: CurrentUser,
    customer_id: int | None = Query(default=None),
    status: OrderStatus | None = Query(default=None, description="按订单状态过滤"),
    billing_type: BillingType | None = Query(default=None, description="按计费方式过滤"),
    keyword: KeywordDep = None,
) -> Page[BillingOrderOut]:
    return await service.list_orders(
        pagination,
        customer_id=customer_scope(user) or customer_id,
        status=status,
        billing_type=billing_type,
        keyword=keyword,
    )


@router.post(
    "/orders",
    response_model=BillingOrderOut,
    status_code=201,
    summary="创建订单",
    dependencies=[manage_only],
)
async def create_order(payload: BillingOrderCreate, service: BillingServiceDep) -> BillingOrderOut:
    return await service.create_order(payload)


@router.get("/orders/{order_id}", response_model=BillingOrderOut, summary="账单明细")
async def get_order(
    order_id: int, service: BillingServiceDep, user: CurrentUser
) -> BillingOrderOut:
    order = await service.get_order(order_id)
    assert_owner(customer_scope(user), order.customer_id, "订单")
    return order


@router.post(
    "/orders/{order_id}/pay",
    response_model=WalletPaymentOut,
    summary="客户自助支付订单",
    dependencies=[pay_only],
)
async def pay_order(
    order_id: int,
    wallet: WalletServiceDep,
    service: BillingServiceDep,
    user: CurrentUser,
) -> WalletPaymentOut:
    """从本人钱包余额支付一张待支付订单，扣款额 = 订单金额。

    先按归属拦人再扣款：客户拿别人的订单号来付，应当是 404（不暴露"这单存在"），
    而不是"扣了别人的钱、订单状态还被改了"。
    """
    order = await service.get_order(order_id)
    assert_owner(customer_scope(user), order.customer_id, "订单")
    return await wallet.pay_order(order_id)


@router.patch(
    "/orders/{order_id}",
    response_model=BillingOrderOut,
    summary="修改订单",
    dependencies=[manage_only],
)
async def update_order(
    order_id: int, payload: BillingOrderUpdate, service: BillingServiceDep
) -> BillingOrderOut:
    return await service.update_order(order_id, payload)


@router.get("/wallet", response_model=WalletOut, summary="钱包余额")
async def get_wallet(
    wallet: WalletServiceDep,
    user: CurrentUser,
    customer_id: int | None = Query(default=None, description="后台角色查客户余额时指名"),
) -> WalletOut:
    """客户中心「消费概览」的余额来源。没有钱包的客户当场开一个 0 元户，不返回 404。"""
    return await wallet.get_wallet(_wallet_target(user, customer_id))


@router.get(
    "/wallet/transactions",
    response_model=Page[WalletTransactionOut],
    summary="钱包流水",
)
async def list_wallet_transactions(
    pagination: PaginationDep,
    wallet: WalletServiceDep,
    user: CurrentUser,
    customer_id: int | None = Query(default=None, description="后台角色查客户流水时指名"),
) -> Page[WalletTransactionOut]:
    """充值 / 支付 / 退差额逐笔留痕，最新在前。"""
    return await wallet.list_transactions(_wallet_target(user, customer_id), pagination)


@router.post(
    "/wallet/recharge",
    response_model=WalletOut,
    summary="钱包充值",
    dependencies=[pay_only],
)
async def recharge_wallet(
    payload: WalletRechargeIn, wallet: WalletServiceDep, user: CurrentUser
) -> WalletOut:
    """充值入账（系统内模拟支付，不接支付网关）。

    客户提交的 ``customer_id`` 一律被 ``_wallet_target`` 覆盖成本人：
    "客户充值"和"后台代客入账"共用一个入口，但前者不可能把钱记到别人账上。
    """
    return await wallet.recharge(
        _wallet_target(user, payload.customer_id), payload.amount, payload.remark
    )
