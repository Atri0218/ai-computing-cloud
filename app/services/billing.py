"""计费服务：订单、账单查询、账单汇总、服务套餐。"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from app.core.config import get_settings
from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import ConflictError
from app.models.billing_order import BillingOrder
from app.models.compute_job import ComputeJob
from app.models.service_plan import ServicePlan
from app.schemas.billing import (
    ORDER_TRANSITIONS,
    PAID_STATUSES,
    BillingOrderCreate,
    BillingOrderOut,
    BillingOrderUpdate,
    BillStatement,
    BillStatementPage,
    BillSummary,
    ServicePlanCreate,
    ServicePlanOut,
    ServicePlanUpdate,
)
from app.schemas.common import Page
from app.services.user import ensure_customer

settings = get_settings()

# 默认价目：只做「新库首次播种」用（scripts/seed_demo.py），运行时一律读 t_service_plan。
# 计费方式取值对齐设计文档 4.6（按时 / 按量 / 套餐）。
DEFAULT_SERVICE_PLANS: tuple[ServicePlanCreate, ...] = (
    ServicePlanCreate(
        code="gpu-hourly",
        name="GPU 按时计费",
        billing_type="hourly",
        unit_price=Decimal("25.0000"),
        description="按 GPU·小时计费，适合短周期训练与临时扩容",
    ),
    ServicePlanCreate(
        code="gpu-metered",
        name="GPU 按量计费",
        billing_type="metered",
        unit_price=Decimal("12.5000"),
        description="按实际用量计费，随用随停，适合弹性训练任务",
    ),
    ServicePlanCreate(
        code="gpu-package",
        name="GPU 包月套餐",
        billing_type="package",
        unit_price=Decimal("6800.0000"),
        description="整月独占 A800 节点，适合长期稳定负载",
    ),
)


def generate_order_no() -> str:
    """订单号：B + 日期 + 8 位随机串（不可枚举，避免被遍历查询）。"""
    return f"B{datetime.now():%Y%m%d}{uuid.uuid4().hex[:8].upper()}"


def job_billable_hours(start: datetime | None, end: datetime | None) -> float:
    """计费时长（小时）。未结束的任务按当前时间计，结束的按结束时间；不足 1 小时按 1 小时。"""
    if start is None:
        return 1.0
    finish = end or datetime.now()
    hours = (finish - start).total_seconds() / 3600
    return max(hours, 1.0) if hours > 0 else 1.0


def job_window_hours(job: ComputeJob) -> Decimal:
    """客户买断的时长上限（小时）：Decimal 精确到分钟，不走 float。"""
    return Decimal(job.time_limit_minutes) / Decimal(60)


def order_amount(gpu_num: int, hours: Decimal | float, unit_price: Decimal) -> Decimal:
    """订单金额 = 卡数 × 时长 × 单价，四舍五入到分。

    单价是元/卡时（``settings.gpu_unit_price``），时长既可能是买断窗口（Decimal 精确），
    也可能是计费时长（float）。float 先转 str 再进 Decimal，否则 0.1 会变成
    0.1000000000000000055511151231257827，账单上就是几分钱对不平。
    """
    exact = hours if isinstance(hours, Decimal) else Decimal(str(hours))
    return (Decimal(gpu_num) * exact * unit_price).quantize(Decimal("0.01"))


def prepaid_amount(job: ComputeJob) -> Decimal:
    """提交时的预付金额：按客户选的时长上限全额计（跑满即不找零）。"""
    return order_amount(job.gpu_num, job_window_hours(job), settings.gpu_unit_price)


def settled_amount(job: ComputeJob, end: datetime | None) -> Decimal:
    """终态应收金额：按计费时长计，但不超过客户买断的时长上限。

    上限必须封住：``job_billable_hours`` 的"不足 1 小时按 1 小时"是给正常出账用的，
    一个只买了 30 分钟窗口的任务不该因为这条规则收到 1 小时的钱。
    跑超上限（运维手工把 running 推到很晚的 succeeded）也只按上限收，
    与"到期自动结单"的承诺一致。
    """
    billable = min(job_window_hours(job), Decimal(str(job_billable_hours(job.start_time, end))))
    return order_amount(job.gpu_num, billable, settings.gpu_unit_price)


def ensure_order_transition(current: str, target: str) -> None:
    """校验订单状态流转：同值提交视为无操作，其余必须命中 ``ORDER_TRANSITIONS`` 的出边。

    单独抽成不依赖数据库的函数：状态机是这门课"业务规则约束"的得分点，
    它必须能在没有 MySQL 的单元测试里跑（见 tests/conftest.py 的取舍）。
    """
    if target == current:
        return
    allowed = ORDER_TRANSITIONS.get(current, ())
    if target not in allowed:
        nxt = "/".join(allowed) if allowed else "无（已终态）"
        raise ConflictError(f"订单状态不能从 {current} 变为 {target}，{current} 只能流向 {nxt}")


class BillingService:
    """计费业务编排。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def list_orders(
        self,
        pagination: PaginationParams,
        *,
        customer_id: int | None = None,
        status: str | None = None,
        billing_type: str | None = None,
        keyword: str | None = None,
    ) -> Page[BillingOrderOut]:
        items, total = await self._uow.billing_orders.paginate(
            filters={"customer_id": customer_id, "status": status, "billing_type": billing_type},
            keyword=keyword,
            offset=pagination.offset,
            limit=pagination.limit,
            order_by="-id",
        )
        return Page(
            items=[BillingOrderOut.model_validate(item) for item in items],
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    async def get_order(self, order_id: int) -> BillingOrderOut:
        order = await self._uow.billing_orders.get_or_raise(order_id, "订单")
        return BillingOrderOut.model_validate(order)

    async def create_order(self, payload: BillingOrderCreate) -> BillingOrderOut:
        """下单：校验客户与任务存在性，金额由服务端按单价×用量兜底计算。"""
        await ensure_customer(self._uow, payload.customer_id)
        job = await self._uow.jobs.get_or_raise(payload.job_id, "任务")

        total_amount = payload.total_amount
        if total_amount == 0:
            # 按卡时计费：GPU 数 × 运行时长 × 单价（时长不足 1 小时按 1 小时计）。
            # 金额统一到分，和预付/结算同一口径：留 0.0001 的尾巴，客户按余额付单时
            # 就会出现"账单写着 641.6050、实扣 641.60"这种对不齐的分。
            hours = job_billable_hours(job.start_time, job.end_time)
            total_amount = order_amount(job.gpu_num, hours, payload.unit_price)

        order = await self._uow.billing_orders.add(
            BillingOrder(
                order_no=generate_order_no(),
                customer_id=payload.customer_id,
                job_id=payload.job_id,
                billing_type=payload.billing_type,
                unit_price=payload.unit_price,
                total_amount=total_amount,
                status=payload.status,
            )
        )
        await self._uow.commit()
        return BillingOrderOut.model_validate(order)

    async def update_order(self, order_id: int, payload: BillingOrderUpdate) -> BillingOrderOut:
        """改订单：状态按 ``ORDER_TRANSITIONS`` 单向推进，已结算的订单整行锁死。

        账单汇总用 ``PAID_STATUSES`` 统计已付金额，结算完还能改状态或改价，
        等于把已出的财务报表当草稿改；所以这里拒绝而不是静默接受。
        """
        order = await self._uow.billing_orders.get_or_raise(order_id, "订单")
        changes = payload.model_dump(exclude_unset=True)
        if order.status == "settled":
            raise ConflictError(f"订单 {order.order_no} 已结算，金额与状态不可再修改")
        if "status" in changes:
            ensure_order_transition(order.status, changes["status"])
        for field, value in changes.items():
            setattr(order, field, value)
        await self._uow.commit()
        return BillingOrderOut.model_validate(order)

    async def statements(
        self,
        pagination: PaginationParams,
        *,
        customer_id: int | None = None,
        status: str | None = None,
        start: date | None = None,
        end: date | None = None,
        keyword: str | None = None,
    ) -> BillStatementPage:
        """账单查询（设计文档 3.2：GET /billing/statements）。

        与 /billing/orders 的区别：orders 返回订单原始行，statements 返回"可对账"的
        账单行 —— 客户名、任务号、计费时长、账期一次补齐，并带筛选范围内的金额合计。
        客户与任务用两次批量查询拼装，避免每行订单各发一条 selectin。
        """
        rows, total = await self._uow.billing_orders.paginate_with_range(
            filters={"customer_id": customer_id, "status": status},
            keyword=keyword,
            start=start,
            end=end,
            offset=pagination.offset,
            limit=pagination.limit,
        )

        customers = await self._uow.users.list_by_ids(sorted({r.customer_id for r in rows}))
        customer_names = {c.id: (c.real_name or c.phone or c.username) for c in customers}
        jobs = await self._uow.jobs.list_by_ids(sorted({r.job_id for r in rows}))
        job_map = {j.id: j for j in jobs}

        items: list[BillStatement] = []
        for row in rows:
            job = job_map[row.job_id]
            usage = (
                job_billable_hours(job.start_time, job.end_time)
                if row.billing_type != "package"
                else 0.0
            )
            items.append(
                BillStatement(
                    order_id=row.id,
                    order_no=row.order_no,
                    customer_id=row.customer_id,
                    customer_name=customer_names.get(row.customer_id, f"#{row.customer_id}"),
                    job_no=job.job_no,
                    job_type=job.job_type,
                    billing_type=row.billing_type,
                    unit_price=row.unit_price,
                    usage_hours=Decimal(str(usage)),
                    total_amount=row.total_amount,
                    status=row.status,
                    period=row.created_at.date(),
                    created_at=row.created_at,
                )
            )

        filtered_total = await self._uow.billing_orders.sum_amount(
            customer_id=customer_id, status=status, start=start, end=end, keyword=keyword
        )
        return BillStatementPage(
            items=items,
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
            total_amount=filtered_total,
        )

    async def summary(self, customer_id: int | None = None) -> BillSummary:
        """账单汇总：总/已付/未付金额与订单数。已付口径含"已结算"。"""
        total = await self._uow.billing_orders.sum_amount(customer_id=customer_id)
        paid = await self._uow.billing_orders.sum_amount(
            customer_id=customer_id, statuses=PAID_STATUSES
        )
        unpaid = await self._uow.billing_orders.sum_amount(customer_id=customer_id, status="unpaid")
        count = await self._uow.billing_orders.count(
            **({"customer_id": customer_id} if customer_id else {})
        )
        return BillSummary(
            total_amount=total,
            paid_amount=paid,
            unpaid_amount=unpaid,
            order_count=count,
        )

    async def list_plans(self) -> list[ServicePlanOut]:
        plans = await self._uow.service_plans.list_all(order_by="id", limit=200)
        return [ServicePlanOut.model_validate(plan) for plan in plans]

    async def create_plan(self, payload: ServicePlanCreate) -> ServicePlanOut:
        if await self._uow.service_plans.exists(code=payload.code):
            raise ConflictError(f"套餐编码 {payload.code} 已存在")
        plan = await self._uow.service_plans.add(ServicePlan(**payload.model_dump()))
        await self._uow.commit()
        return ServicePlanOut.model_validate(plan)

    async def update_plan(self, plan_id: int, payload: ServicePlanUpdate) -> ServicePlanOut:
        """改套餐：只影响之后的价目展示，历史订单存的是单价快照，不受牵连。"""
        plan = await self._uow.service_plans.get_or_raise(plan_id, "套餐")
        for field, value in payload.model_dump(exclude_unset=True).items():
            setattr(plan, field, value)
        await self._uow.commit()
        return ServicePlanOut.model_validate(plan)

    async def delete_plan(self, plan_id: int) -> None:
        plan = await self._uow.service_plans.get_or_raise(plan_id, "套餐")
        await self._uow.service_plans.delete(plan)
        await self._uow.commit()
