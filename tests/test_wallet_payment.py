"""客户钱包与自助支付测试：预付扣款、余额不足回滚、提前结束退差额、越权隔离。

三种驱动方式各司其职：
- 接口用例（``client`` / 管理员夹具）验"客户点得到、也拦得住"——状态码、文案、
  行级隔离只能在真路由上验；
- 服务用例（``factory`` 夹具）验"到期结单不退款"这类要靠传未来时刻才能触发的口径；
- 金额一律转成 Decimal 再比：Pydantic 把 Decimal 序列化成 JSON 字符串，
  拿 ``float`` 比会在几分钱上假绿。

库隔离口径与 tests/test_mandatory_items.py 一致（``ai_cloud_test`` + itest 前缀），
演示库 ai_cloud 一行都不会被碰到。用例里新建的客户都是 0 元户，需要花钱的地方
一律用 ``fund_wallet`` 走真接口充值，不手改数据库。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from app.core.config import get_settings
from app.core.security import hash_password
from app.db.uow import UnitOfWork
from app.models.user import User
from app.schemas.job import JobSubmitIn
from app.schemas.pool import ResourcePoolCreate
from app.services.compute_job import ComputeJobService
from app.services.resource_pool import ResourcePoolService
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from tests.test_mandatory_items import (  # noqa: F401
    TEST_ASYNC_URL,
    admin,
    client,
    code,
    fund_wallet,
    login,
    payload_of,
    schema,
)

_PREFIX = get_settings().api_v1_prefix
PRICE = get_settings().gpu_unit_price

# 单价不写死：所有金额都按"卡数 × 小时 × 配置单价"现算，将来调价只会让用例跟着变，
# 不会出现"配置改了、用例还在验 25 元"的假失败。


@pytest.fixture()
def factory(schema) -> async_sessionmaker[AsyncSession]:
    """服务级会话工厂：需要把 ``now`` 推到未来才能验"到期结单不退钱"。"""
    engine = create_async_engine(TEST_ASYNC_URL, poolclass=NullPool)
    try:
        yield async_sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    finally:
        engine.sync_engine.dispose()


def _pool(client: TestClient, headers: dict[str, str], gpu: int = 8) -> int:
    return payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("walpool"),
                "pool_name": "钱包测试池",
                "pool_type": "hybrid",
                "total_gpu": gpu,
                "total_cpu": gpu * 8,
            },
            headers=headers,
        )
    )["id"]


def _new_customer(
    client: TestClient, admin: dict[str, str], label: str
) -> tuple[int, dict[str, str]]:
    """建一个 0 元客户并登录，返回 (客户 ID, token 头)。

    走真接口建号正是为了验 ``UserService.create_user`` 会顺手开户：
    开户只在迁移里做的话，新建的客户第一次提交任务就会失败。
    """
    username = code(label)
    customer_id = payload_of(
        client.post(
            f"{_PREFIX}/users",
            json={
                "username": username,
                "password": "ITest#Cust-2026",
                "real_name": f"钱包用例{label}",
                "role": "customer",
            },
            headers=admin,
        )
    )["id"]
    return customer_id, login(client, username, "ITest#Cust-2026")


def _balance(
    client: TestClient, headers: dict[str, str], customer_id: int | None = None
) -> Decimal:
    """读余额（管理员指名客户，客户角色由后端强制锁到本人）。Decimal 出参是字符串。"""
    params = {"customer_id": customer_id} if customer_id else None
    data = payload_of(client.get(f"{_PREFIX}/billing/wallet", params=params, headers=headers))
    return Decimal(str(data["balance"]))


def _submit(
    client: TestClient,
    headers: dict[str, str],
    *,
    customer_id: int,
    pool_id: int,
    minutes: int,
    gpu: int = 2,
    cpu: int = 8,
) -> dict[str, Any]:
    return payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={
                "pool_id": pool_id,
                "job_type": "training",
                "customer_id": customer_id,
                "gpu_num": gpu,
                "cpu_num": cpu,
                "time_limit_minutes": minutes,
            },
            headers=headers,
        )
    )


def _orders(client: TestClient, headers: dict[str, str], customer_id: int) -> list[dict]:
    return payload_of(
        client.get(
            f"{_PREFIX}/billing/orders", params={"customer_id": customer_id}, headers=headers
        )
    )["items"]


def _txns(
    client: TestClient, headers: dict[str, str], customer_id: int | None = None
) -> list[dict]:
    params = {"customer_id": customer_id} if customer_id else None
    return payload_of(
        client.get(f"{_PREFIX}/billing/wallet/transactions", params=params, headers=headers)
    )["items"]


# ------------------------- 提交即出单、即扣款 -------------------------


def test_submit_opens_paid_order_and_deducts_wallet(
    client: TestClient, admin: dict[str, str]
) -> None:
    """代客提交同样扣客户余额：管理员点提交不等于免费用算力。"""
    customer_id, _ = _new_customer(client, admin, "prepay")
    fund_wallet(client, admin, customer_id)
    before = _balance(client, admin, customer_id)
    pool_id = _pool(client, admin)

    # 60 分钟 × 2 卡 = 1 小时 × 2 卡 × 单价
    job = _submit(client, admin, customer_id=customer_id, pool_id=pool_id, minutes=60)
    expect = (Decimal("2") * Decimal("1") * PRICE).quantize(Decimal("0.01"))

    assert Decimal(str(job["paid_amount"])) == expect
    assert Decimal(str(job["balance_after"])) == before - expect
    assert _balance(client, admin, customer_id) == before - expect

    prepay = [
        row for row in _orders(client, admin, customer_id) if row["order_no"] == job["order_no"]
    ]
    assert len(prepay) == 1, "提交必须恰好出一张单"
    assert prepay[0]["status"] == "paid", "预付单出仓即已支付，不该再等管理员点一次"
    assert prepay[0]["source"] == "job_prepay", "来源要能和后台补录的账单区分开"
    assert prepay[0]["job_id"] == job["id"]

    kinds = [row["kind"] for row in _txns(client, admin, customer_id)]
    assert kinds.count("pay") == 1 and "recharge" in kinds, f"充值与扣款都要留痕，实际 {kinds}"
    pay = next(row for row in _txns(client, admin, customer_id) if row["kind"] == "pay")
    assert Decimal(str(pay["amount"])) == expect
    assert pay["order_no"] == job["order_no"], "流水要能直接对到订单号"


def test_insufficient_balance_leaves_no_job_order_or_reservation(
    client: TestClient, admin: dict[str, str]
) -> None:
    """关键回归：扣不到钱就必须什么都没发生。

    半成的提交比失败更难收拾——任务已经在跑、算力已经被预占、账单上却没有这一单，
    欠费就成了既成事实。所以三连断言：没有任务行、没有订单、池占用还是 0。
    """
    customer_id, _ = _new_customer(client, admin, "poor")
    assert _balance(client, admin, customer_id) == Decimal("0"), "新建客户应是 0 元户"
    pool_id = _pool(client, admin, gpu=4)

    rejected = client.post(
        f"{_PREFIX}/jobs",
        json={
            "pool_id": pool_id,
            "job_type": "training",
            "customer_id": customer_id,
            "gpu_num": 1,
            "cpu_num": 4,
            "time_limit_minutes": 30,
        },
        headers=admin,
    )
    assert rejected.status_code == 409, (
        f"余额不足应 409，实际 {rejected.status_code} {rejected.text}"
    )
    message = rejected.json()["message"]
    assert "余额不足" in message and "充值" in message, f"文案要给出可执行的下一步，实际 {message}"

    jobs = payload_of(
        client.get(f"{_PREFIX}/jobs", params={"customer_id": customer_id}, headers=admin)
    )
    assert jobs["total"] == 0, "被拒的提交不能留下任务行"
    assert _orders(client, admin, customer_id) == [], "被拒的提交不能留下订单"
    pool = payload_of(client.get(f"{_PREFIX}/pools/{pool_id}", headers=admin))
    assert (pool["used_gpu"], pool["used_cpu"]) == (0, 0), "被拒的提交不能预占算力"

    # 充上钱再提交同一份请求：应当原样成功，说明刚才失败的不是参数或权限问题
    fund_wallet(client, admin, customer_id, amount="100")
    job = _submit(client, admin, customer_id=customer_id, pool_id=pool_id, minutes=30, gpu=1, cpu=4)
    assert job["status"] == "running"


# --------------------------- 退差额 ---------------------------


def test_early_finish_refunds_difference(client: TestClient, admin: dict[str, str]) -> None:
    """买了 10 小时、1 小时内就取消：按计费时长只收 1 小时，其余退回余额。"""
    customer_id, headers = _new_customer(client, admin, "refund")
    fund_wallet(client, admin, customer_id)
    pool_id = _pool(client, admin)

    job = _submit(client, headers, customer_id=customer_id, pool_id=pool_id, minutes=600)
    prepaid = Decimal(str(job["paid_amount"]))
    assert prepaid == (Decimal("2") * Decimal("10") * PRICE).quantize(Decimal("0.01"))
    after_pay = _balance(client, admin, customer_id)

    canceled = payload_of(client.post(f"{_PREFIX}/jobs/{job['id']}/cancel", headers=headers))
    assert canceled["status"] == "canceled"

    # "不足 1 小时按 1 小时"是设计文档 4.6 的计费口径，所以最少要收 1 小时
    due = (Decimal("2") * Decimal("1") * PRICE).quantize(Decimal("0.01"))
    refund = prepaid - due
    assert refund > 0, "10 小时预付减去 1 小时计费时长必须还有差额可退"
    assert _balance(client, admin, customer_id) == after_pay + refund

    order = next(
        row for row in _orders(client, admin, customer_id) if row["order_no"] == job["order_no"]
    )
    assert Decimal(str(order["total_amount"])) == due, "订单金额要落到实际应收，不能还挂着预付全额"

    refund_txn = next(row for row in _txns(client, admin, customer_id) if row["kind"] == "refund")
    assert Decimal(str(refund_txn["amount"])) == refund
    assert Decimal(str(refund_txn["balance_after"])) == after_pay + refund
    pool = payload_of(client.get(f"{_PREFIX}/pools/{pool_id}", headers=admin))
    assert (pool["used_gpu"], pool["used_cpu"]) == (0, 0), "退款那次流转同样要归还算力"


async def test_deadline_settle_refunds_nothing(factory) -> None:
    """跑满所购时长自动结单：实际时长 == 上限，差额恒为 0，所以后台循环不碰钱包。

    这条是"退差额"的对偶。不验它就无法区分"没退是因为金额算对了"
    和"退差额逻辑根本没生效"。
    """
    pool_id = await _service_pool(factory)
    async with factory() as session:
        uow = UnitOfWork(session)
        user = await uow.users.add(
            User(
                username=code("settled"),
                password_hash=hash_password("ITest#Cust-2026"),
                real_name="到期结单客户",
                role="customer",
                status="enabled",
            )
        )
        wallet = await uow.wallets.open_for_customer(user.id)
        wallet.balance = Decimal("10000")
        await uow.commit()
        customer_id = user.id

    async with factory() as session:
        submitted = await ComputeJobService(UnitOfWork(session)).submit(
            JobSubmitIn(
                job_type="training",
                customer_id=customer_id,
                pool_id=pool_id,
                gpu_num=2,
                cpu_num=8,
                time_limit_minutes=60,
            )
        )
        start = submitted.start_time or datetime.now()
        paid = Decimal(str(submitted.paid_amount))

    # 推过到期时刻一分钟：自动结单按所购上限计，不该产生任何退款
    async with factory() as session:
        await ComputeJobService(UnitOfWork(session)).sweep(start + timedelta(minutes=61))

    async with factory() as session:
        uow = UnitOfWork(session)
        wallet_row = await uow.wallets.get_by_customer(customer_id)
        txns = await uow.wallet_txns.list_all(
            filters={"wallet_id": wallet_row.id}, order_by="id", limit=50
        )
        order_row = await uow.billing_orders.get_job_prepay(submitted.id)

    assert wallet_row.balance == Decimal("10000") - paid, "到期结单不该再往余额里加钱"
    assert [t.kind for t in txns] == ["pay"], f"只应有一笔扣款流水，实际 {[t.kind for t in txns]}"
    assert Decimal(str(order_row.total_amount)) == paid, "跑满时长后订单金额就是预付全额"


async def _service_pool(f: async_sessionmaker[AsyncSession]) -> int:
    async with f() as session:
        pool = await ResourcePoolService(UnitOfWork(session)).create_pool(
            ResourcePoolCreate(
                pool_code=code("svcpool"),
                pool_name="服务级钱包测试池",
                pool_type="hybrid",
                total_gpu=8,
                total_cpu=64,
            )
        )
        return pool.id


# --------------------- 自助支付与越权隔离 ---------------------


def _unpaid_order(client: TestClient, admin: dict[str, str], customer_id: int, amount: str) -> int:
    """后台补录一张待支付订单（线下出账的口径），返回订单 ID。

    补录单要挂在任务上（``t_billing_order.job_id`` NOT NULL），所以先替该客户提交一个任务；
    调用方必须保证客户余额够那一单的预付。
    """
    job = _submit(
        client,
        admin,
        customer_id=customer_id,
        pool_id=_pool(client, admin, gpu=2),
        minutes=10,
        gpu=1,
        cpu=1,
    )
    return payload_of(
        client.post(
            f"{_PREFIX}/billing/orders",
            json={
                "customer_id": customer_id,
                "job_id": job["id"],
                "billing_type": "hourly",
                "unit_price": "1.0000",
                "total_amount": amount,
            },
            headers=admin,
        )
    )["id"]


def test_customer_pays_own_unpaid_order(client: TestClient, admin: dict[str, str]) -> None:
    """客户自己把待支付订单付掉：不再依赖管理员改状态。"""
    customer_id, headers = _new_customer(client, admin, "selfpay")
    # 先给 50：够那一单的任务预付（几元），不够付 88 的补录单，正好用来验"没钱付不了"
    fund_wallet(client, admin, customer_id, amount="50")
    order_id = _unpaid_order(client, admin, customer_id, "88.00")
    before = _balance(client, admin, customer_id)

    poor = client.post(f"{_PREFIX}/billing/orders/{order_id}/pay", headers=headers)
    assert poor.status_code == 409, f"没钱就付不了单，实际 {poor.status_code} {poor.text}"
    assert "余额不足" in poor.json()["message"]
    assert _balance(client, admin, customer_id) == before, "被拒的支付不能动余额"

    fund_wallet(client, admin, customer_id, amount="100")
    paid = payload_of(client.post(f"{_PREFIX}/billing/orders/{order_id}/pay", headers=headers))
    assert paid["order"]["status"] == "paid"
    assert Decimal(str(paid["amount"])) == Decimal("88.00")
    assert Decimal(str(paid["balance_after"])) == before + Decimal("100") - Decimal("88.00")

    again = client.post(f"{_PREFIX}/billing/orders/{order_id}/pay", headers=headers)
    assert again.status_code == 409, "重复支付必须被拦，否则同一笔钱会扣两次"
    assert _balance(client, admin, customer_id) == before + Decimal("100") - Decimal("88.00")


def test_pay_quantizes_sub_cent_order_amount_to_cents(
    client: TestClient, admin: dict[str, str]
) -> None:
    """补录单带 4 位小数时，扣款必须落到分，且订单金额、流水、余额差写同一个数。

    存量数据里确实有 641.6050 这样的金额（出账口径改成到分之前，create_order 按 0.0001 算）。
    照原值扣，页面提示"扣 ¥641.61"而余额实际少了 ¥641.6050——账单、流水、余额
    三者对不上，差的就是这几厘。量化用 Decimal 默认的 half-even，与 order_amount 同口径。
    """
    customer_id, headers = _new_customer(client, admin, "cent")
    fund_wallet(client, admin, customer_id, amount="1000")
    order_id = _unpaid_order(client, admin, customer_id, "641.6050")
    before = _balance(client, admin, customer_id)
    stored = client.get(f"{_PREFIX}/billing/orders/{order_id}", headers=admin).json()["data"]
    assert Decimal(str(stored["total_amount"])) == Decimal("641.6050"), (
        "补录单允许带厘，只能在出账口径上拦"
    )

    paid = payload_of(client.post(f"{_PREFIX}/billing/orders/{order_id}/pay", headers=headers))
    amount = Decimal(str(paid["amount"]))
    assert amount == Decimal("641.6050").quantize(Decimal("0.01"))
    assert Decimal(str(paid["order"]["total_amount"])) == amount, "付完的账单金额要等于实扣"
    assert _balance(client, admin, customer_id) == before - amount
    assert Decimal(str(_txns(client, headers)[0]["amount"])) == amount


def test_customer_cannot_touch_others_money(client: TestClient, admin: dict[str, str]) -> None:
    """三条越权路径都要拦住：付别人的单、把充值记到别人头上、后台不指名客户就想看总余额。

    这些接口的入参里都带着 customer_id 或 order_id，客户端一改就串了；
    行级隔离只能在后端做（customer_scope），前端隐藏不算防护。
    """
    alice_id, _ = _new_customer(client, admin, "alice")
    bob_id, bob = _new_customer(client, admin, "bob")
    fund_wallet(client, admin, alice_id, amount="50")
    order_id = _unpaid_order(client, admin, alice_id, "10.00")
    alice_before = _balance(client, admin, alice_id)
    fund_wallet(client, admin, bob_id, amount="100")
    bob_before = _balance(client, admin, bob_id)

    steal = client.post(f"{_PREFIX}/billing/orders/{order_id}/pay", headers=bob)
    assert steal.status_code == 404, (
        f"付别人的单要按不存在处理（不泄露订单是否存在），实际 {steal.status_code}"
    )
    assert _balance(client, admin, bob_id) == bob_before, "越权请求不能已经把 Bob 的钱扣了"
    assert _balance(client, admin, alice_id) == alice_before, "Alice 的订单也不该被动过"

    # 客户传别人的 ID 充值：目标被强制改回本人
    forced = client.post(
        f"{_PREFIX}/billing/wallet/recharge",
        json={"customer_id": alice_id, "amount": "50"},
        headers=bob,
    )
    assert payload_of(forced)["customer_id"] == bob_id, "客户充值只能进自己账户"
    assert _balance(client, admin, alice_id) == alice_before

    # 后台角色不指名客户就不该拿到"全平台余额"
    missing = client.get(f"{_PREFIX}/billing/wallet", headers=admin)
    assert missing.status_code == 422, f"后台角色查余额必须指名客户，实际 {missing.status_code}"


def test_wallet_reads_reject_non_customers(client: TestClient, admin: dict[str, str]) -> None:
    """钱包只服务客户：拿运维/调度员的 ID 来查余额不该当场开户，而是 404。

    懒开户是为了不让客户看到 10004，但它不能变成"任何 user 都能被开出一张钱包"——
    那样余额表里会混进没有消费主体的人，账单汇总与预算都对不上。
    """
    username = code("opswallet")
    staff_id = payload_of(
        client.post(
            f"{_PREFIX}/users",
            json={
                "username": username,
                "password": "ITest#Ops-2026",
                "real_name": "运维不该有钱包",
                "role": "operator",
            },
            headers=admin,
        )
    )["id"]
    assert (
        client.get(
            f"{_PREFIX}/billing/wallet", params={"customer_id": staff_id}, headers=admin
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"{_PREFIX}/billing/wallet/transactions",
            params={"customer_id": staff_id},
            headers=admin,
        ).status_code
        == 404
    )


def test_transactions_are_scoped_to_owner(client: TestClient, admin: dict[str, str]) -> None:
    """客户查流水只看到自己的那几笔。"""
    alice_id, alice = _new_customer(client, admin, "alice2")
    _, bob = _new_customer(client, admin, "bob2")
    fund_wallet(client, admin, alice_id, amount="30")

    mine = payload_of(client.get(f"{_PREFIX}/billing/wallet/transactions", headers=alice))
    assert mine["total"] == 1, f"客户只应看到自己那一笔充值，实际 {mine['total']} 笔"
    assert mine["items"][0]["kind"] == "recharge"

    other = payload_of(client.get(f"{_PREFIX}/billing/wallet/transactions", headers=bob))
    assert other["total"] == 0, "没有流水的客户应得到空列表，而不是别人的流水"


def test_scheduler_role_cannot_move_money(client: TestClient, admin: dict[str, str]) -> None:
    """调度员管算力不管资金：billing:pay 不含 scheduler，billing:view 也不含。"""
    username = code("sched")
    payload_of(
        client.post(
            f"{_PREFIX}/users",
            json={
                "username": username,
                "password": "ITest#Sched-2026",
                "real_name": "调度资金权限用例",
                "role": "scheduler",
            },
            headers=admin,
        )
    )
    headers = login(client, username, "ITest#Sched-2026")
    recharge = client.post(
        f"{_PREFIX}/billing/wallet/recharge",
        json={"customer_id": 1, "amount": "1"},
        headers=headers,
    )
    assert recharge.status_code == 403, f"调度员不能充值，实际 {recharge.status_code}"
    read = client.get(f"{_PREFIX}/billing/wallet", params={"customer_id": 1}, headers=headers)
    assert read.status_code == 403, "调度员也不该读到别人的余额"


def test_registration_opens_wallet(client: TestClient, admin: dict[str, str]) -> None:
    """自助注册的客户也要有户：否则第一单必然因为"没有钱包"失败。"""
    username = code("reg")
    reg = client.post(
        f"{_PREFIX}/auth/register",
        json={
            "username": username,
            "password": "ITest#Reg-2026",
            "confirm_password": "ITest#Reg-2026",
            "real_name": "注册开户用例",
        },
    )
    assert reg.status_code == 200, reg.text
    headers = {"Authorization": f"Bearer {reg.json()['data']['access_token']}"}
    wallet = payload_of(client.get(f"{_PREFIX}/billing/wallet", headers=headers))
    assert Decimal(str(wallet["balance"])) == Decimal("0"), "注册开户的余额是 0，不授予任何购买力"


def test_role_flip_to_customer_opens_wallet(client: TestClient, admin: dict[str, str]) -> None:
    """运维被改成客户时补开户，改完之后能直接充值。"""
    username = code("flip")
    staff_id = payload_of(
        client.post(
            f"{_PREFIX}/users",
            json={
                "username": username,
                "password": "ITest#Flip-2026",
                "real_name": "改角色开户用例",
                "role": "operator",
            },
            headers=admin,
        )
    )["id"]
    payload_of(
        client.patch(f"{_PREFIX}/users/{staff_id}", json={"role": "customer"}, headers=admin)
    )
    wallet = payload_of(
        client.get(f"{_PREFIX}/billing/wallet", params={"customer_id": staff_id}, headers=admin)
    )
    assert wallet["customer_id"] == staff_id
    fund_wallet(client, admin, staff_id, amount="20")
    assert _balance(client, admin, staff_id) == Decimal("20")
