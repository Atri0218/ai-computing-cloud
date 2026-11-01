"""客户钱包服务：余额查询、充值、订单支付与提前结束的退差额。

钱的三条规矩写在这里，改代码前先读这三条：

1. **余额只在本模块里改**，且一律先 ``FOR UPDATE`` 锁住钱包行，同一事务里追加一条流水。
   余额与流水不同步就是记账事故，只改数字不记账更糟——事后没人能解释差了多少。
2. **取锁顺序固定为「资源池 -> 钱包」**。任务提交先锁池再动余额，状态流转
   （``ComputeJobService.update_status``）先释放池占用再退款。反过来取会和并发提交
   形成一对死锁，而且只在高峰期偶发，排查成本极高。
3. **金额全程 Decimal**，比较与扣减都不经过 float。DB 列是 Numeric(18,4)，
   出账口径统一量化到分（见 ``billing.order_amount``）。

充值是系统内模拟入账：这里不接任何支付网关，钱从哪个渠道来的凭据在平台外，
所以流水的 ``remark`` 必须写清来源，审计时才对得上线下单据。
"""

from __future__ import annotations

from decimal import Decimal

from app.core.config import get_settings
from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import ConflictError
from app.models.billing_order import BillingOrder
from app.models.compute_job import ComputeJob
from app.models.wallet import Wallet
from app.models.wallet_transaction import WalletTransaction
from app.schemas.billing import BillingOrderOut
from app.schemas.common import Page
from app.schemas.wallet import WalletOut, WalletPaymentOut, WalletTransactionOut
from app.services.billing import generate_order_no, prepaid_amount, settled_amount
from app.services.user import ensure_customer

settings = get_settings()

# 预付订单的来源标记：退款只认这张单（见 BillingOrderRepository.get_job_prepay）
ORDER_SOURCE_PREPAY = "job_prepay"


async def _lock_wallet(uow: UnitOfWork, customer_id: int) -> Wallet:
    """按客户取钱包并加行锁；历史遗留没开过户的当场补开一户。

    补开的余额是 0，不授予任何购买力：紧接着的余额校验会把它按"未充值"处理，
    所以这里不会绕过扣款，只是让读路径不必把 10004 甩给客户。
    """
    wallet = await uow.wallets.lock_for_customer(customer_id)
    if wallet is None:
        wallet = await uow.wallets.open_for_customer(customer_id)
    return wallet


def _amount_text(value: Decimal) -> str:
    """金额文案统一两位小数，避免报错里出现 12.500000 这种尾巴。"""
    return f"{value.quantize(Decimal('0.01'))}"


async def prepay_job_order(uow: UnitOfWork, job: ComputeJob) -> tuple[BillingOrder, Decimal]:
    """任务提交时出订单并从客户余额预付，返回 (订单, 扣款后余额)。

    与 ``ComputeJobService.submit`` 同事务、由调用方提交：余额不足时抛 409，
    刚插好的任务行与资源池预占一起回滚。这个"要么全成、要么全无"是预付的底线——
    任务已经跑起来却扣不到钱，等于把欠费变成既成事实。

    订单直接写成 ``paid``：``unpaid -> paid`` 是 ``ORDER_TRANSITIONS`` 里唯一指向
    paid 的出边，而这张单从生成的那一刻起就已经收到钱了。
    """
    amount = prepaid_amount(job)
    wallet = await _lock_wallet(uow, job.customer_id)
    if wallet.balance < amount:
        raise ConflictError(
            f"余额不足：本单需 ¥{_amount_text(amount)}，当前余额 ¥{_amount_text(wallet.balance)}，"
            "请到「客户中心 - 消费概览」充值后重试"
        )

    order = await uow.billing_orders.add(
        BillingOrder(
            order_no=generate_order_no(),
            customer_id=job.customer_id,
            job_id=job.id,
            billing_type="hourly",
            unit_price=settings.gpu_unit_price,
            total_amount=amount,
            status="paid",
            source=ORDER_SOURCE_PREPAY,
        )
    )
    wallet.balance -= amount
    await uow.wallet_txns.add(
        WalletTransaction(
            wallet_id=wallet.id,
            kind="pay",
            amount=amount,
            balance_after=wallet.balance,
            order_id=order.id,
            remark=f"任务 {job.job_no} 预付 {job.time_limit_minutes} 分钟",
        )
    )
    return order, wallet.balance


async def refund_unused_balance(uow: UnitOfWork, job: ComputeJob) -> Decimal:
    """任务提前进入终态时，把没跑完的那段预付金额退回余额，返回退款额（不退款为 0）。

    谁调用：``update_status`` 把任务推到 succeeded/failed/canceled 的那一刻。
    到期自动结单不走这里——那种情况实际时长 == 所购上限，差额恒为 0，
    没必要为一次空退款去锁钱包行（见 ``settled_amount`` 的上限封顶）。

    没有预付订单的任务（本功能上线前的存量行、或后台补录账单的任务）静默返回 0：
    它们本来就没从余额扣过钱，退钱反而是凭空印钞。
    """
    order = await uow.billing_orders.get_job_prepay(job.id)
    if order is None:
        return Decimal("0")

    due = settled_amount(job, job.end_time)
    refund = (order.total_amount - due).quantize(Decimal("0.01"))
    if refund <= 0:
        return Decimal("0")

    wallet = await _lock_wallet(uow, job.customer_id)
    order.total_amount = due
    wallet.balance += refund
    await uow.wallet_txns.add(
        WalletTransaction(
            wallet_id=wallet.id,
            kind="refund",
            amount=refund,
            balance_after=wallet.balance,
            order_id=order.id,
            remark=f"任务 {job.job_no} 提前结束（{job.status}），按计费时长退差额",
        )
    )
    return refund


class WalletService:
    """钱包读侧 + 客户自助的两类资金动作（充值、支付订单）。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def get_wallet(self, customer_id: int) -> WalletOut:
        """查余额。没有户就开一个（余额 0）：客户进「消费概览」不该看到 10004。

        先验"这个 ID 确实是个客户"再决定开不开户——懒开户是给读路径兜底的，
        不是"任何 user 都能领一张钱包"的口子，否则余额表里会混进没有消费主体的人。
        """
        await ensure_customer(self._uow, customer_id)
        wallet = await self._uow.wallets.get_by_customer(customer_id)
        if wallet is None:
            wallet = await self._uow.wallets.open_for_customer(customer_id)
            await self._uow.commit()
        return WalletOut.model_validate(wallet)

    async def list_transactions(
        self, customer_id: int, pagination: PaginationParams
    ) -> Page[WalletTransactionOut]:
        """流水分页（最新在前）。没开过户的客户得到空列表，不是报错。"""
        await ensure_customer(self._uow, customer_id)
        wallet = await self._uow.wallets.get_by_customer(customer_id)
        if wallet is None:
            return Page(items=[], total=0, page=pagination.page, page_size=pagination.page_size)

        rows, total = await self._uow.wallet_txns.paginate(
            filters={"wallet_id": wallet.id},
            offset=pagination.offset,
            limit=pagination.limit,
            order_by="-id",
        )
        # 订单号批量反查：与本表按 order_id 关联，避免逐行 selectin
        order_ids = sorted({row.order_id for row in rows if row.order_id})
        order_no_map: dict[int, str] = {}
        if order_ids:
            orders = await self._uow.billing_orders.list_all(
                filters={"id": order_ids}, order_by="id", limit=len(order_ids)
            )
            order_no_map = {o.id: o.order_no for o in orders}

        items = [
            WalletTransactionOut.model_validate(row).model_copy(
                update={"order_no": order_no_map.get(row.order_id or 0)}
            )
            for row in rows
        ]
        return Page(items=items, total=total, page=pagination.page, page_size=pagination.page_size)

    async def recharge(
        self, customer_id: int, amount: Decimal, remark: str = "线上充值"
    ) -> WalletOut:
        """充值入账（模拟支付，不动订单）。

        金额上限由 ``WalletRechargeIn`` 把关，这里只负责锁行 + 记账：
        充值不校验余额，所以唯一要防的是并发充值互相覆盖——必须当前读加锁后再累加。
        """
        await ensure_customer(self._uow, customer_id)
        wallet = await _lock_wallet(self._uow, customer_id)
        wallet.balance += amount
        await self._uow.wallet_txns.add(
            WalletTransaction(
                wallet_id=wallet.id,
                kind="recharge",
                amount=amount,
                balance_after=wallet.balance,
                order_id=None,
                remark=remark,
            )
        )
        await self._uow.commit()
        return WalletOut.model_validate(wallet)

    async def pay_order(self, order_id: int) -> WalletPaymentOut:
        """客户自助支付一张待支付订单。

        必须显式拦"已经付过的单"：``ensure_order_transition`` 对同值提交是静默 no-op
        （给 PATCH 幂等用），照它走下去就会把同一笔钱再扣一次——支付接口上
        "重复请求不该重复扣款"这件事不能靠状态机顺带保证。
        """
        order = await self._uow.billing_orders.get_or_raise(order_id, "订单")
        if order.status != "unpaid":
            raise ConflictError(
                f"订单 {order.order_no} 当前是 {order.status}，只有待支付的订单需要支付"
            )

        wallet = await _lock_wallet(self._uow, order.customer_id)
        # 出账统一到分：后台补录的订单按 0.0001 计（见 BillingService.create_order），
        # 照原值扣就会出现"提示 ¥641.61、余额实际少 ¥641.6050"的一分钱对不上。
        # 扣款、流水、订单金额三处写同一个数，账单与钱包才不会各说各话。
        amount = order.total_amount.quantize(Decimal("0.01"))
        order.total_amount = amount
        if wallet.balance < amount:
            raise ConflictError(
                f"余额不足：本单需 ¥{_amount_text(amount)}，当前余额 "
                f"¥{_amount_text(wallet.balance)}，请先充值"
            )

        wallet.balance -= amount
        order.status = "paid"
        await self._uow.wallet_txns.add(
            WalletTransaction(
                wallet_id=wallet.id,
                kind="pay",
                amount=amount,
                balance_after=wallet.balance,
                order_id=order.id,
                remark=f"支付订单 {order.order_no}",
            )
        )
        await self._uow.commit()
        return WalletPaymentOut(
            order_id=order.id,
            order_no=order.order_no,
            amount=amount,
            balance_after=wallet.balance,
            order=BillingOrderOut.model_validate(order),
        )
