"""必过项（评分表 3.3）集成测试：真接口、真鉴权、真数据库。

跑法：``uv run pytest tests/test_mandatory_items.py -v``

连不上本机 MySQL 时整模块 skip —— 没有数据库的机器上 ``pytest`` 仍然全绿，
也不会让"环境没准备好"看起来像"功能有缺陷"。

库隔离：所有读写都落在 ``<db_name>_test``（默认 ``ai_cloud_test``），
表由本文件用 ``Base.metadata.create_all`` 建，演示库 ``ai_cloud`` 一行都不会被碰到。
写入的行一律带 ``itest`` 前缀 + 随机后缀，可重复运行而不冲突。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import pytest
from app.core.config import get_settings
from app.db.base import Base
from app.db.session import get_session
from app.db.uow import UnitOfWork
from app.main import create_app
from app.models import User
from app.services.auth import make_password_hash
from app.services.compute_job import ComputeJobService
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

settings = get_settings()
TEST_DB = f"{settings.db_name}_test"
_PREFIX = settings.api_v1_prefix

# 在已拼好的 DSN 上换库名，而不是重新拼一遍：口令里出现 @ / : 时重拼会拼出坏 URL
_BASE, _SEP, _DB = settings.sqlalchemy_database_uri.rpartition("/")
TEST_ASYNC_URL = f"{_BASE}{_SEP}{quote(TEST_DB, safe='')}"
TEST_SYNC_URL = TEST_ASYNC_URL.replace("mysql+aiomysql", "mysql+pymysql")

# 只存在于测试库的一次性凭据：不是任何真实系统的账号，也不会出现在配置模板里
ADMIN_USER, ADMIN_PW = "itest_admin", "ITest#Admin-2026"
CUSTOMER_USER, CUSTOMER_PW = "itest_customer", "ITest#Cust-2026"

# 测试客户的钱包额度（元）。提交任务会真实扣款，所以先给钱；
# 单笔订单最多几十元，这个额度够整轮用例用完还不剩担忧。
TEST_WALLET_BALANCE = Decimal("100000")

PROTECTED = (
    "/devices",
    "/pools",
    "/jobs",
    "/alerts",
    "/users",
    "/billing/orders",
)


def _mysql_reachable() -> bool:
    import pymysql

    try:
        conn = pymysql.connect(
            host=settings.db_host,
            port=settings.db_port,
            user=settings.db_user,
            password=settings.db_password,
            connect_timeout=3,
        )
    except Exception:  # noqa: BLE001 驱动冒出的类型很杂：OperationalError / socket / 认证错误
        return False
    conn.close()
    return True


if not _mysql_reachable():
    pytest.skip(
        f"MySQL {settings.db_host}:{settings.db_port} 不可达，跳过必过项集成测试",
        allow_module_level=True,
    )


def _settle_leftover_jobs() -> None:
    """把往轮遗留的 queued/running 任务收尾，让本模块从"没有活任务"的状态开始。

    为什么必须清：并行上限把 queued+running 一起算进 50 个额度，而 HTTP 用例不跑后台
    调度循环（不进 lifespan），提交出来的任务永远停在 running。几十轮累积之后，症状是
    所有涉及提交的用例一起报 422「客户并行任务数已达上限」——看起来像功能坏了。
    用被测代码自己的 sweep 结单而不是删行：既不放走释放逻辑，也顺手验证了它。
    两轮是必需的：queued 行要先被起调才有到期时刻，而起调时刻就是传入的 now，
    同一轮里 `now + 时长 > now`，只能靠第二轮把它结掉。
    """

    async def run() -> None:
        engine = create_async_engine(TEST_ASYNC_URL, poolclass=NullPool)
        try:
            factory = async_sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
            for moment in (datetime(2999, 1, 1), datetime(3001, 1, 1)):
                async with factory() as session:
                    await ComputeJobService(UnitOfWork(session)).sweep(moment)
        finally:
            await engine.dispose()

    asyncio.run(run())


@pytest.fixture(scope="module")
def schema() -> Iterator[Engine]:
    """建测试库、建表、幂等种两个用户（整个模块共享一次）。

    用 create_all 而不是 alembic：测试要的是"模型定义的表结构"，而 alembic 得把
    全局配置改指向另一个库，代价大于收益。表结构与迁移是否一致另有 `alembic check`。
    """
    import pymysql

    conn = pymysql.connect(
        host=settings.db_host,
        port=settings.db_port,
        user=settings.db_user,
        password=settings.db_password,
        charset="utf8mb4",
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{TEST_DB}` "
                "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        conn.commit()
    finally:
        conn.close()

    engine = create_engine(TEST_SYNC_URL, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for username, password, role, real_name in (
            (ADMIN_USER, ADMIN_PW, "admin", "集成测试管理员"),
            (CUSTOMER_USER, CUSTOMER_PW, "customer", "集成测试客户"),
        ):
            if conn.execute(select(User.id).where(User.username == username)).first() is None:
                conn.execute(
                    insert(User).values(
                        username=username,
                        password_hash=make_password_hash(password),
                        real_name=real_name,
                        role=role,
                        status="enabled",
                    )
                )
        # 提交任务现在会从钱包余额扣款，所以每个测试客户都必须先有钱：没钱的表现是
        # 提交用例集体 409「余额不足」，看起来像调度或计费坏了，其实是夹具没给钱。
        # 每轮都盖成固定额度（而不是只在缺户时插一行），这样"上一轮把钱花光了"
        # 不会伪装成"这一轮功能有缺陷"。customer_id 上有唯一键，ON DUPLICATE 即幂等。
        conn.execute(
            text(
                "INSERT INTO t_wallet (customer_id, balance, created_at, updated_at) "
                "SELECT id, :cash, NOW(), NOW() FROM t_user WHERE role = 'customer' "
                "ON DUPLICATE KEY UPDATE balance = :cash"
            ),
            {"cash": TEST_WALLET_BALANCE},
        )
    _settle_leftover_jobs()
    try:
        yield engine
    finally:
        _settle_leftover_jobs()
        engine.dispose()


def _new_client() -> tuple[TestClient, AsyncEngine]:
    """新建一套 app + 连接池。

    每次建新引擎正是"重启服务"的等价物：NullPool 不保留任何空闲连接，
    新池子只能从 MySQL 磁盘上的数据里读，读得到才叫持久化。
    """
    engine = create_async_engine(TEST_ASYNC_URL, poolclass=NullPool)
    factory = async_sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    async def session_override() -> Any:
        async with factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app = create_app()
    app.dependency_overrides[get_session] = session_override
    # 不用 with TestClient：那会进 lifespan 去初始化指向演示库的真实引擎
    return TestClient(app), engine


@pytest.fixture()
def client(schema: Engine) -> Iterator[TestClient]:
    test_client, engine = _new_client()
    try:
        yield test_client
    finally:
        engine.sync_engine.dispose()


def login(client: TestClient, username: str, password: str) -> dict[str, str]:
    response = client.post(
        f"{_PREFIX}/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['data']['access_token']}"}


@pytest.fixture()
def admin(client: TestClient) -> dict[str, str]:
    return login(client, ADMIN_USER, ADMIN_PW)


def code(suffix: str) -> str:
    return f"itest-{suffix}-{uuid.uuid4().hex[:6]}"


def payload_of(response: Any) -> Any:
    assert response.status_code in (200, 201), f"{response.status_code} {response.text}"
    return response.json()["data"]


def fund_wallet(
    client: TestClient, headers: dict[str, str], customer_id: int, amount: str = "100000"
) -> None:
    """给用例里现建的客户充值（后台代客入账）。

    ``schema`` 夹具只给"夹具运行时已存在的客户"发钱，用例中途新建的客户是 0 元户，
    提交任务会 409。走真接口而不是直插 t_wallet：顺带证明代客入账这条路径本身是通的。
    """
    payload_of(
        client.post(
            f"{_PREFIX}/billing/wallet/recharge",
            json={"customer_id": customer_id, "amount": amount},
            headers=headers,
        )
    )


# ----------------------------- 必过项 1：CRUD 完整 -----------------------------
def test_device_crud_roundtrip(client: TestClient, admin: dict[str, str]) -> None:
    """新增 → 列表 → 筛选 → 详情 → 修改 → 删除 → 删除后 404。"""
    dc = code("dev").upper()
    created = payload_of(
        client.post(
            f"{_PREFIX}/devices",
            json={"device_code": dc, "device_type": "server", "status": "idle"},
            headers=admin,
        )
    )
    did = created["id"]
    assert did > 0

    page = payload_of(
        client.get(
            f"{_PREFIX}/devices", params={"device_type": "server", "page_size": 5}, headers=admin
        )
    )
    assert page["page_size"] == 5 and page["total"] >= 1, "分页信封字段必须齐全"
    assert did in [row["id"] for row in page["items"]], "新建设备应出现在同类型筛选结果里"
    assert all(row["device_type"] == "server" for row in page["items"]), "筛选必须真的生效"

    assert payload_of(client.get(f"{_PREFIX}/devices/{did}", headers=admin))["device_code"] == dc

    assert (
        payload_of(
            client.patch(f"{_PREFIX}/devices/{did}", json={"status": "running"}, headers=admin)
        )["status"]
        == "running"
    )

    deleted = client.delete(f"{_PREFIX}/devices/{did}", headers=admin)
    assert deleted.status_code == 204, deleted.text
    assert client.get(f"{_PREFIX}/devices/{did}", headers=admin).status_code == 404


def test_pool_crud_roundtrip(client: TestClient, admin: dict[str, str]) -> None:
    """资源池走完同一套 CRUD：它是任务调度的依赖实体，缺一个动词演示就会断。"""
    created = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("pool"),
                "pool_name": "集成测试池",
                "pool_type": "gpu",
                "total_gpu": 8,
            },
            headers=admin,
        )
    )
    pid = created["id"]
    assert created["status"] == "active", "未显式传状态时应走 Schema 默认值"

    page = payload_of(client.get(f"{_PREFIX}/pools", params={"pool_type": "gpu"}, headers=admin))
    assert pid in [row["id"] for row in page["items"]]

    updated = payload_of(
        client.patch(f"{_PREFIX}/pools/{pid}", json={"total_gpu": 16}, headers=admin)
    )
    assert updated["total_gpu"] == 16

    assert client.delete(f"{_PREFIX}/pools/{pid}", headers=admin).status_code == 204
    assert client.get(f"{_PREFIX}/pools/{pid}", headers=admin).status_code == 404


def test_pool_type_locks_the_other_dimension(client: TestClient, admin: dict[str, str]) -> None:
    """类型与另一种算力总量的绑定写在接口上，不只写在页面的 disabled 上。

    为什么要服务端也拦：绕过前端直接 POST 一样能写出"GPU 池挂着 1024 CPU 总量"，
    而选池只看两项余量、看板按类型分类，这种行会让 GPU 池悄悄接走 CPU 配额。
    """
    for pool_type, wrong_field, hint in (
        ("gpu", "total_cpu", "CPU 总量"),
        ("cpu", "total_gpu", "GPU 总量"),
    ):
        body = {
            "pool_code": code(f"lock{pool_type}"),
            "pool_name": "类型绑定测试池",
            "pool_type": pool_type,
            "total_gpu": 8,
            "total_cpu": 64,
        }
        rejected = client.post(f"{_PREFIX}/pools", json=body, headers=admin)
        assert rejected.status_code == 422, (
            f"{pool_type} 池带 {wrong_field} 应 422，实际 {rejected.text}"
        )
        assert rejected.json()["code"] == 10002
        assert hint in rejected.json()["message"], (
            f"文案要点名被禁的那一维并给出出路，实际 {rejected.json()['message']}"
        )

    created = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("lockok"),
                "pool_name": "类型绑定通过池",
                "pool_type": "gpu",
                "total_gpu": 8,
            },
            headers=admin,
        )
    )
    assert created["total_cpu"] == 0, "GPU 池的另一维总量应当是 0"
    # 绑定只在请求碰到类型或总量时生效：改名字这种无关字段不该被牵连
    renamed = payload_of(
        client.patch(
            f"{_PREFIX}/pools/{created['id']}", json={"pool_name": "改过名的池"}, headers=admin
        )
    )
    assert renamed["pool_name"] == "改过名的池"
    assert client.delete(f"{_PREFIX}/pools/{created['id']}", headers=admin).status_code == 204


# --------------------------- 必过项 2：重启后数据仍在 ---------------------------
def test_data_survives_engine_restart(client: TestClient, admin: dict[str, str]) -> None:
    """换一套全新引擎 + 全新 app 再读一次。

    旧连接池已销毁、ORM 身份映射也不存在，这时还能读到，才证明数据在 MySQL 里，
    而不是活在应用内存中。
    """
    dc = code("reboot").upper()
    did = payload_of(
        client.post(
            f"{_PREFIX}/devices",
            json={"device_code": dc, "device_type": "storage", "status": "idle"},
            headers=admin,
        )
    )["id"]

    second, second_engine = _new_client()
    try:
        again = payload_of(
            second.get(f"{_PREFIX}/devices/{did}", headers=login(second, ADMIN_USER, ADMIN_PW))
        )
        assert again["device_code"] == dc
        assert again["device_type"] == "storage"
    finally:
        # 收尾删除，测试库不留垃圾；用第一套 client（它还活着）
        client.delete(f"{_PREFIX}/devices/{did}", headers=admin)
        second_engine.sync_engine.dispose()


# ----------------------- 必过项 3：非法输入 / 业务约束 -----------------------
@pytest.mark.parametrize(
    ("body", "why"),
    [
        (
            {"device_code": "itest-badtype", "device_type": "cpu"},
            "类型字典外（设计文档无 cpu 设备）",
        ),
        (
            {"device_code": "itest-badstat", "device_type": "server", "status": "online"},
            "状态字典外（online 不是设备状态）",
        ),
        ({"device_code": "ab"}, "设备编码短于 min_length=2"),
        (
            {"device_code": "itest-oob", "device_type": "server", "cpu_cores": 99999},
            "cpu_cores 越上界 le=1024",
        ),
    ],
)
def test_illegal_input_rejected(
    client: TestClient, admin: dict[str, str], body: dict[str, Any], why: str
) -> None:
    """非法输入必须当场拒绝，并给出统一结构与可读消息（前端不用猜）。"""
    response = client.post(f"{_PREFIX}/devices", json=body, headers=admin)
    assert response.status_code == 422, f"{why} 应 422，实际 {response.status_code} {response.text}"
    body_out = response.json()
    assert set(body_out) == {"code", "message", "data"} and body_out["data"] is None
    assert body_out["code"] == 10002, f"参数校验应收敛到业务码 10002，实际 {body_out['code']}"
    assert body_out["message"], "错误消息不能为空，否则前端只能显示一句'请求失败'"


def test_business_constraints_rejected(client: TestClient, admin: dict[str, str]) -> None:
    """唯一键、跨字段校验、状态机都要在服务端拦下。

    三条规则在前端都能绕过（改一次 fetch 就能提交），服务端拦截才是得分点。
    """
    dc = code("dup").upper()
    body = {"device_code": dc, "device_type": "network", "status": "idle"}
    first = payload_of(client.post(f"{_PREFIX}/devices", json=body, headers=admin))
    dup = client.post(f"{_PREFIX}/devices", json=body, headers=admin)
    assert dup.status_code == 409, f"重复设备编码应 409，实际 {dup.status_code} {dup.text}"
    assert dup.json()["code"] == 10009
    client.delete(f"{_PREFIX}/devices/{first['id']}", headers=admin)

    bad_job = client.post(
        f"{_PREFIX}/jobs",
        json={"job_type": "training", "customer_id": 1, "gpu_num": 0, "cpu_num": 0},
        headers=admin,
    )
    assert bad_job.status_code == 422, "GPU/CPU 同时为 0 的任务必须被 model_validator 拦下"

    pid = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("ompool"),
                "pool_name": "状态机测试池",
                "pool_type": "gpu",
                "total_gpu": 4,
            },
            headers=admin,
        )
    )["id"]
    customer_id = payload_of(client.get(f"{_PREFIX}/users/customer-options", headers=admin))[0][
        "id"
    ]
    job_id = payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={"pool_id": pid, "job_type": "training", "customer_id": customer_id, "gpu_num": 1},
            headers=admin,
        )
    )["id"]
    oid = payload_of(
        client.post(
            f"{_PREFIX}/billing/orders",
            json={
                "customer_id": customer_id,
                "job_id": job_id,
                "billing_type": "hourly",
                "unit_price": "1.0000",
                "total_amount": "1.0000",
            },
            headers=admin,
        )
    )["id"]

    skip = client.patch(
        f"{_PREFIX}/billing/orders/{oid}", json={"status": "settled"}, headers=admin
    )
    assert skip.status_code == 409, f"跳级应 409，实际 {skip.status_code} {skip.text}"
    assert (
        payload_of(
            client.patch(f"{_PREFIX}/billing/orders/{oid}", json={"status": "paid"}, headers=admin)
        )["status"]
        == "paid"
    )
    back = client.patch(f"{_PREFIX}/billing/orders/{oid}", json={"status": "unpaid"}, headers=admin)
    assert back.status_code == 409, f"回退应 409，实际 {back.status_code} {back.text}"
    assert (
        payload_of(
            client.patch(
                f"{_PREFIX}/billing/orders/{oid}", json={"status": "settled"}, headers=admin
            )
        )["status"]
        == "settled"
    )
    locked = client.patch(
        f"{_PREFIX}/billing/orders/{oid}", json={"total_amount": "0.0100"}, headers=admin
    )
    assert locked.status_code == 409, "已结算订单必须整行锁定（金额进入对账口径）"


def test_pool_capacity_guards(client: TestClient, admin: dict[str, str]) -> None:
    """资源池三条完整性规则都在服务端拦下：缩容、占用中改类型，释放后才放行。

    为什么单独测：这三条只改数据库行，不看请求格式，Pydantic 拦不住；
    一旦放行就是"利用率 > 100%"或"CPU 池挂着已分配 GPU"这种自相矛盾的行，
    而调度和看板都按这些列做统计，脏数据会一路带到报表里。
    """
    pid = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("cap"),
                "pool_name": "容量守卫池",
                "pool_type": "hybrid",
                "total_gpu": 4,
                "total_cpu": 32,
            },
            headers=admin,
        )
    )["id"]
    customer_id = payload_of(client.get(f"{_PREFIX}/users/customer-options", headers=admin))[0][
        "id"
    ]
    job_id = payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={
                "pool_id": pid,
                "job_type": "training",
                "customer_id": customer_id,
                "gpu_num": 2,
            },
            headers=admin,
        )
    )["id"]
    assert payload_of(client.get(f"{_PREFIX}/pools/{pid}", headers=admin))["used_gpu"] == 2

    shrink = client.patch(f"{_PREFIX}/pools/{pid}", json={"total_gpu": 1}, headers=admin)
    assert shrink.status_code == 409, f"总量缩到已用量以下应 409，实际 {shrink.text}"

    flip = client.patch(f"{_PREFIX}/pools/{pid}", json={"pool_type": "cpu"}, headers=admin)
    assert flip.status_code == 409, f"占用中改类型应 409，实际 {flip.text}"
    assert payload_of(client.get(f"{_PREFIX}/pools/{pid}", headers=admin))["pool_type"] == (
        "hybrid"
    ), "被拒的 PATCH 不能留下半个改动"

    assert (
        payload_of(client.post(f"{_PREFIX}/jobs/{job_id}/cancel", headers=admin))["status"]
        == "canceled"
    )
    assert payload_of(client.get(f"{_PREFIX}/pools/{pid}", headers=admin))["used_gpu"] == 0
    # 占用清了还不能直接改成 CPU 池：GPU 总量 4 还挂在行上，改了就成了"CPU 池卖 GPU"。
    half_flip = client.patch(f"{_PREFIX}/pools/{pid}", json={"pool_type": "cpu"}, headers=admin)
    assert half_flip.status_code == 422, f"类型与总量矛盾应 422，实际 {half_flip.text}"
    assert "GPU 总量" in half_flip.json()["message"]
    released = client.patch(
        f"{_PREFIX}/pools/{pid}", json={"pool_type": "cpu", "total_gpu": 0}, headers=admin
    )
    assert payload_of(released)["pool_type"] == "cpu", "把另一维总量一并清零就允许改类型"

    blocked = client.delete(f"{_PREFIX}/pools/{pid}", headers=admin)
    assert blocked.status_code == 409, (
        f"任务行还在，池就删不掉（外键 RESTRICT），要的是服务层给的可读原因：{blocked.text}"
    )
    assert "历史任务" in blocked.json()["message"]

    # 空池照常能删：上一条 409 是"有历史"拦住的，不是删除功能本身坏了
    empty = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("empty"),
                "pool_name": "空池",
                "pool_type": "cpu",
                "total_cpu": 16,
            },
            headers=admin,
        )
    )["id"]
    assert client.delete(f"{_PREFIX}/pools/{empty}", headers=admin).status_code == 204


def test_succeeded_job_releases_quota(client: TestClient, admin: dict[str, str]) -> None:
    """跑成功的任务必须把预占的算力还回池子 —— 三种终态口径一致。

    为什么单独测：submit 从 queued 就开始预占，释放点却曾经只写在 failed/canceled 上。
    succeeded 是最正常的流程，全程不报错，漏掉的配额永久留在 used_gpu 里，
    攒够之后表现就是"设备明明空闲，新任务还是排队或报余量不足"，只能靠手改数据掩盖。
    """
    pid = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("succ"),
                "pool_name": "成功归还池",
                "pool_type": "hybrid",
                "total_gpu": 8,
                "total_cpu": 32,
            },
            headers=admin,
        )
    )["id"]
    customer_options = payload_of(client.get(f"{_PREFIX}/users/customer-options", headers=admin))
    customer_id = customer_options[0]["id"]
    job_id = payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={
                "pool_id": pid,
                "job_type": "training",
                "customer_id": customer_id,
                "gpu_num": 3,
                "cpu_num": 6,
            },
            headers=admin,
        )
    )["id"]
    occupied = payload_of(client.get(f"{_PREFIX}/pools/{pid}", headers=admin))
    assert (occupied["used_gpu"], occupied["used_cpu"]) == (3, 6), "提交即预占"

    for status in ("running", "succeeded"):
        moved = client.patch(
            f"{_PREFIX}/jobs/{job_id}/status", json={"status": status}, headers=admin
        )
        assert moved.status_code == 200, f"{status} 流转应当放行：{moved.text}"

    freed = payload_of(client.get(f"{_PREFIX}/pools/{pid}", headers=admin))
    assert (freed["used_gpu"], freed["used_cpu"]) == (0, 0), (
        "成功后算力必须归还，否则池只会越用越满"
    )

    again = client.patch(
        f"{_PREFIX}/jobs/{job_id}/status", json={"status": "running"}, headers=admin
    )
    assert again.status_code == 409, "终态不可再流转，也就不会被重复释放"


def test_user_delete_respects_billing_history(client: TestClient, admin: dict[str, str]) -> None:
    """外键 RESTRICT 的两种结局都要能删对：干净的客户删得掉，有用量的客户说清为什么删不掉。"""
    clean = code("cust")
    cid = payload_of(
        client.post(
            f"{_PREFIX}/users",
            json={
                "username": clean,
                "password": "ITest#Cust-2026",
                "real_name": "无用量客户",
                "role": "customer",
            },
            headers=admin,
        )
    )["id"]
    assert client.delete(f"{_PREFIX}/users/{cid}", headers=admin).status_code == 204

    busy = code("busy")
    uid = payload_of(
        client.post(
            f"{_PREFIX}/users",
            json={
                "username": busy,
                "password": "ITest#Cust-2026",
                "real_name": "有用量客户",
                "role": "customer",
            },
            headers=admin,
        )
    )["id"]
    # 新建客户是 0 元户，而提交任务要先扣余额——先给它充值，否则这条用例
    # 断言的"有订单的客户删不掉"根本走不到（提交就 409 了）
    fund_wallet(client, admin, uid)
    pid = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("custpool"),
                "pool_name": "客户删除测试池",
                "pool_type": "gpu",
                "total_gpu": 4,
            },
            headers=admin,
        )
    )["id"]
    payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={"pool_id": pid, "job_type": "training", "customer_id": uid, "gpu_num": 1},
            headers=admin,
        )
    )

    blocked = client.delete(f"{_PREFIX}/users/{uid}", headers=admin)
    assert blocked.status_code == 409, f"有任务的客户应删不掉，实际 {blocked.text}"
    assert "不能删除" in blocked.json()["message"] and "disabled" in blocked.json()["message"], (
        "文案要说清挡住删除的是哪类数据，并给出可执行替代（停用）"
    )
    assert client.get(f"{_PREFIX}/users/{uid}", headers=admin).status_code == 200


# --------------------------- 必过项 4：鉴权与口令 ---------------------------


def test_unauthenticated_requests_rejected(client: TestClient) -> None:
    """全部业务路由都要拦，不能只拦一两个；401 也走统一信封。"""
    for path in PROTECTED:
        response = client.get(f"{_PREFIX}{path}")
        assert response.status_code == 401, f"{path} 未登录应 401，实际 {response.status_code}"
        assert response.json()["code"] == 401
    garbage = client.get(f"{_PREFIX}/devices", headers={"Authorization": "Bearer not.a.jwt"})
    assert garbage.status_code == 401


def test_low_privilege_token_rejected(client: TestClient) -> None:
    """客户角色的真 token 也进不了设备表与用户表：权限不足是 403，不是 401。

    这条比"没带 token"更有说服力——身份是真的，只是授权不够。
    """
    headers = login(client, CUSTOMER_USER, CUSTOMER_PW)
    assert client.get(f"{_PREFIX}/devices", headers=headers).status_code == 403
    assert client.get(f"{_PREFIX}/users", headers=headers).status_code == 403


def test_customer_reads_pools_but_cannot_write_them(
    client: TestClient, admin: dict[str, str]
) -> None:
    """资源池读侧对客户放开、写侧一个字没放。

    放开读是为了让客户提交任务时自己挑池、看到余量；但池总量、状态、配额都是运营口径，
    客户能改就等于自己给自己扩容。两个方向都要钉住：GET 必须 200（否则前端下拉是空的，
    "能选池"只存在于文档里），POST/PATCH/DELETE 与配额分配必须 403。
    """
    created = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("custread"),
                "pool_name": "客户可读池",
                "pool_type": "hybrid",
                "total_gpu": 6,
                "total_cpu": 48,
            },
            headers=admin,
        )
    )
    headers = login(client, CUSTOMER_USER, CUSTOMER_PW)
    self_id = payload_of(client.get(f"{_PREFIX}/auth/me", headers=headers))["id"]
    page = payload_of(client.get(f"{_PREFIX}/pools", headers=headers))
    assert page["items"], "客户要读得到池列表，选池下拉才有内容"
    # 详情按 id 单查，不翻列表页找：测试库不清档，池和任务一样一轮轮累积，
    # 靠分页边界找某一行的用例迟早会莫名变红。
    mine = payload_of(client.get(f"{_PREFIX}/pools/{created['id']}", headers=headers))
    assert mine["pool_code"] == created["pool_code"]
    assert {"total_gpu", "used_gpu", "total_cpu", "used_cpu"} <= set(mine), "余量要算得出来"

    denied = (
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("custwrite"),
                "pool_name": "客户建池",
                "pool_type": "gpu",
                "total_gpu": 4,
            },
            headers=headers,
        ),
        client.patch(f"{_PREFIX}/pools/{created['id']}", json={"total_gpu": 1}, headers=headers),
        client.delete(f"{_PREFIX}/pools/{created['id']}", headers=headers),
        client.post(
            f"{_PREFIX}/pools/quota",
            json={"pool_id": created["id"], "customer_id": self_id, "gpu_num": 1},
            headers=headers,
        ),
    )
    assert [r.status_code for r in denied] == [403, 403, 403, 403], "池的写接口对客户必须全拦"
    after = payload_of(client.get(f"{_PREFIX}/pools/{created['id']}", headers=admin))
    assert after["total_gpu"] == 6, "被拒的写操作不能留下半个改动"


def test_customer_can_choose_pool_on_submit(client: TestClient, admin: dict[str, str]) -> None:
    """客户点名的资源池要真的被采纳，并且占用记在同一个池上。

    放开 pool:view 之后，"客户提交=后端另挑一个池"就不成立了：
    页面上选的是 A 池，落库也必须还是 A 池，否则余量显示与实际分配各说各话。
    """
    headers = login(client, CUSTOMER_USER, CUSTOMER_PW)
    me = payload_of(client.get(f"{_PREFIX}/auth/me", headers=headers))
    pid = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("custpick"),
                "pool_name": "客户自选池",
                "pool_type": "hybrid",
                "total_gpu": 4,
                "total_cpu": 32,
            },
            headers=admin,
        )
    )["id"]

    job = payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={
                "pool_id": pid,
                "job_type": "training",
                "customer_id": me["id"],
                "gpu_num": 1,
                "cpu_num": 4,
                "time_limit_minutes": 30,
            },
            headers=headers,
        )
    )
    assert job["pool_id"] == pid, "客户选的池不能被后端悄悄换掉"
    assert job["status"] == "running"

    pool = payload_of(client.get(f"{_PREFIX}/pools/{pid}", headers=headers))
    assert (pool["used_gpu"], pool["used_cpu"]) == (1, 4), "预占要记在客户选的那个池上"


def test_register_cannot_grant_admin(client: TestClient) -> None:
    """注册接口带 role=admin 也不能提权：角色由服务端写死为 customer。"""
    username = code("reg")
    reg = client.post(
        f"{_PREFIX}/auth/register",
        json={
            "username": username,
            "password": "ITest#Reg-2026",
            "confirm_password": "ITest#Reg-2026",
            "real_name": "注册提权尝试",
            "role": "admin",
        },
    )
    assert reg.status_code == 200, reg.text
    me = payload_of(
        client.get(
            f"{_PREFIX}/auth/me",
            headers={"Authorization": f"Bearer {reg.json()['data']['access_token']}"},
        )
    )
    assert me["role"] == "customer", f"注册即提权：拿到角色 {me['role']}"


def test_passwords_are_argon2id_and_never_returned(
    schema: Engine, client: TestClient, admin: dict[str, str]
) -> None:
    """库里只有 Argon2id 哈希，且任何响应都不出现口令字段。"""
    with schema.connect() as conn:
        rows = conn.execute(select(User.username, User.password_hash)).all()
    assert rows, "测试库应已种入用户"
    for username, password_hash in rows:
        assert password_hash.startswith("$argon2id$"), f"{username} 的哈希不是 Argon2id"
        assert len(password_hash) > 60, "哈希长度异常，像被截断的明文"
        for secret in (ADMIN_PW, CUSTOMER_PW):
            assert secret not in password_hash, f"{username} 的行里出现明文口令"

    listed = client.get(f"{_PREFIX}/users", headers=admin)
    assert listed.status_code == 200
    assert "password" not in listed.text.lower(), "用户列表响应不能带任何口令字段"


def test_wrong_password_rejected(client: TestClient) -> None:
    response = client.post(
        f"{_PREFIX}/auth/login", json={"username": ADMIN_USER, "password": "wrong-password-here"}
    )
    assert response.status_code == 401
    assert response.json()["code"] == 10001


def test_logout_invalidates_old_token(client: TestClient) -> None:
    """登出后旧 access token 立刻失效（token_version 自增，不是 jti 黑名单表）。"""
    headers = login(client, ADMIN_USER, ADMIN_PW)
    assert client.get(f"{_PREFIX}/auth/me", headers=headers).status_code == 200
    assert client.post(f"{_PREFIX}/auth/logout", headers=headers).status_code == 200
    assert client.get(f"{_PREFIX}/auth/me", headers=headers).status_code == 401


# --------------------------- 关键字搜索 ---------------------------
def _new_device(client: TestClient, admin: dict[str, str], tag: str) -> dict[str, Any]:
    """建一台带随机后缀的设备，返回整行；关键字用例都靠这个后缀当搜索词。"""
    dc = code(tag).upper()
    created = payload_of(
        client.post(
            f"{_PREFIX}/devices",
            json={"device_code": dc, "device_type": "server", "status": "idle"},
            headers=admin,
        )
    )
    created["device_code"] = dc
    return created


def test_device_keyword_hits_and_misses(client: TestClient, admin: dict[str, str]) -> None:
    """关键字必须真的下推到 SQL：命中数、未命中、大小写折叠、翻页总数同源。"""
    device = _new_device(client, admin, "kw")
    tail = device["device_code"].rsplit("-", 1)[1]

    hit = payload_of(client.get(f"{_PREFIX}/devices", params={"keyword": tail}, headers=admin))
    assert hit["total"] >= 1, "刚建的设备搜不到"
    assert device["id"] in [row["id"] for row in hit["items"]]
    assert all(tail in row["device_code"] for row in hit["items"]), "关键字只是排序不算过滤"

    # utf8mb4_unicode_ci 让 LIKE 天然大小写不敏感，用户不必在意 GPU / gpu
    lowered = payload_of(
        client.get(f"{_PREFIX}/devices", params={"keyword": tail.lower()}, headers=admin)
    )
    assert lowered["total"] == hit["total"]

    miss = payload_of(
        client.get(f"{_PREFIX}/devices", params={"keyword": code("nope")}, headers=admin)
    )
    assert miss["total"] == 0 and miss["items"] == []

    # total 与当页必须同一组 WHERE：先分页再过滤会出现"总共 1 条、第一页 0 条"
    paged = payload_of(
        client.get(f"{_PREFIX}/devices", params={"keyword": tail, "page_size": 1}, headers=admin)
    )
    assert paged["total"] == hit["total"] and len(paged["items"]) == 1


def test_keyword_wildcards_are_escaped(client: TestClient, admin: dict[str, str]) -> None:
    """裸 % 会退化成 LIKE '%'，一个字符就能把"筛过的列表"变回全表。"""
    device = _new_device(client, admin, "esc")
    tail = device["device_code"].rsplit("-", 1)[1]
    assert (
        payload_of(client.get(f"{_PREFIX}/devices", params={"keyword": tail}, headers=admin))[
            "total"
        ]
        >= 1
    )

    for wildcard in ("%", "_"):
        page = payload_of(
            client.get(f"{_PREFIX}/devices", params={"keyword": wildcard}, headers=admin)
        )
        assert page["total"] == 0, f"{wildcard} 未转义：搜出 {page['total']} 条"
        combined = payload_of(
            client.get(f"{_PREFIX}/devices", params={"keyword": tail + wildcard}, headers=admin)
        )
        assert combined["total"] == 0, f"{tail}{wildcard} 被当成前缀通配符"


def test_alert_keyword_searches_by_device_code(client: TestClient, admin: dict[str, str]) -> None:
    """t_alert 只存 device_id，按设备编码搜告警得跨表——运营手里只有编码，没有内部 id。"""
    device = _new_device(client, admin, "alrt")
    tail = device["device_code"].rsplit("-", 1)[1]
    alert = payload_of(
        client.post(
            f"{_PREFIX}/alerts",
            json={
                "device_id": device["id"],
                "alert_type": "temp",
                "level": "critical",
                "content": code("alrtcontent"),
                "alert_time": "2026-01-01T10:00:00",
            },
            headers=admin,
        )
    )

    by_code = payload_of(client.get(f"{_PREFIX}/alerts", params={"keyword": tail}, headers=admin))
    assert alert["id"] in [row["id"] for row in by_code["items"]], "跨表按设备编码搜告警没命中"

    # 列表要把编码带出来：运营台账上是 GPU-A01 这种编码，内部 id 对他们没有意义
    assert alert["device_code"] == device["device_code"], "上报告警要回显设备编码"
    row = next(item for item in by_code["items"] if item["id"] == alert["id"])
    assert row["device_code"] == device["device_code"], "告警列表必须自带编码"

    by_content = payload_of(
        client.get(f"{_PREFIX}/alerts", params={"keyword": alert["content"]}, headers=admin)
    )
    assert [row["id"] for row in by_content["items"]] == [alert["id"]]

    # 关键字与等值过滤是 AND：级别对不上就该是空结果，而不是把关键字丢掉
    combo = payload_of(
        client.get(f"{_PREFIX}/alerts", params={"keyword": tail, "level": "info"}, headers=admin)
    )
    assert combo["total"] == 0


def test_statement_total_shares_list_conditions(client: TestClient, admin: dict[str, str]) -> None:
    """账单合计与列表行必须同一套 WHERE。

    旧实现把 status 漏在了 sum_amount 外面：筛"已付"时行数是已付的，金额却是全表总额，
    对账时差一个数量级。合计走 float 也会栽在几分钱上，所以断言用 Decimal。
    """
    pool_id = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("kwpool"),
                "pool_name": "关键字测试池",
                "pool_type": "gpu",
                "total_gpu": 4,
            },
            headers=admin,
        )
    )["id"]
    customer_id = payload_of(client.get(f"{_PREFIX}/users/customer-options", headers=admin))[0][
        "id"
    ]
    # 按 id 单查，别扫 /users 的第一页找：测试库不清档，注册用例每跑一轮就多十几个客户，
    # 行数早就越过 page_size 了——扫页会在某一天突然 StopIteration，看起来像权限或用例坏了。
    username = payload_of(client.get(f"{_PREFIX}/users/{customer_id}", headers=admin))["username"]
    job_id = payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={
                "pool_id": pool_id,
                "job_type": "training",
                "customer_id": customer_id,
                "gpu_num": 1,
            },
            headers=admin,
        )
    )["id"]
    amounts = {}
    for label, total in (("paid", "1.0000"), ("unpaid", "2.5000")):
        order = payload_of(
            client.post(
                f"{_PREFIX}/billing/orders",
                json={
                    "customer_id": customer_id,
                    "job_id": job_id,
                    "billing_type": "hourly",
                    "unit_price": "1.0000",
                    "total_amount": total,
                },
                headers=admin,
            )
        )
        amounts[label] = Decimal(total)
        if label == "paid":
            payload_of(
                client.patch(
                    f"{_PREFIX}/billing/orders/{order['id']}",
                    json={"status": "paid"},
                    headers=admin,
                )
            )

    def _aggregate_and_rows(params: dict[str, str]) -> tuple[Decimal, Decimal]:
        """逐页累加行金额，与接口回给的合计对账。

        测试库不清档，同一筛选条件下的样本每轮都在长（"已付"早就超过一页了），
        原来"只取第一页 + 断言 total == len(items)"会莫名变红；而 total_amount 是
        跨全表的聚合，只有拿全量行去比才测得到它。
        """
        row_amounts: list[Decimal] = []
        aggregate = Decimal("0")
        page = 1
        while True:
            data = payload_of(
                client.get(
                    f"{_PREFIX}/billing/statements",
                    params={**params, "page": page, "page_size": 100},
                    headers=admin,
                )
            )
            aggregate = Decimal(str(data["total_amount"]))
            row_amounts.extend(Decimal(str(row["total_amount"])) for row in data["items"])
            if not data["items"]:
                break
            if len(row_amounts) >= data["total"]:
                assert data["total"] == len(row_amounts), f"{params} 翻页没走完"
                break
            page += 1
        return aggregate, sum(row_amounts, Decimal("0"))

    for params in ({"status": "paid"}, {"keyword": username}):
        aggregate, row_sum = _aggregate_and_rows(params)
        assert aggregate == row_sum, f"{params} 的合计与逐行累加不一致"

    both, _ = _aggregate_and_rows({"status": "paid", "keyword": username})
    assert both >= amounts["paid"]


def test_agent_action_confirmation_changes_real_business_records(
    client: TestClient, admin: dict[str, str]
) -> None:
    """处置单只有二次确认后才执行，并用重新查询的真实结果完成验证。"""
    customer_id = payload_of(client.get(f"{_PREFIX}/users/customer-options", headers=admin))[0][
        "id"
    ]
    fund_wallet(client, admin, customer_id)
    pool = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("agentpool"),
                "pool_name": "Agent 处置测试池",
                "pool_type": "gpu",
                "total_gpu": 4,
            },
            headers=admin,
        )
    )
    job = payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={
                "pool_id": pool["id"],
                "job_type": "training",
                "customer_id": customer_id,
                "gpu_num": 1,
                "time_limit_minutes": 30,
            },
            headers=admin,
        )
    )
    proposal = payload_of(
        client.post(
            f"{_PREFIX}/agent-tools/action-proposals",
            json={
                "action_type": "job_cancel",
                "target_ref": job["job_no"],
                "summary": "取消测试任务",
                "reason": "集成测试验证人工确认后的真实任务处置",
                "payload": {},
            },
            headers={**admin, "X-Agent-Scope": "job", "X-Trace-ID": code("trace")},
        )
    )
    assert proposal["status"] == "pending_confirmation"
    assert payload_of(client.get(f"{_PREFIX}/jobs/{job['id']}", headers=admin))["status"] == (
        "running"
    )

    confirmed = payload_of(
        client.post(
            f"{_PREFIX}/agent-actions/{proposal['id']}/confirm",
            json={"action_no": proposal["action_no"], "confirm": True},
            headers=admin,
        )
    )
    assert confirmed["status"] == "succeeded"
    assert confirmed["verification"]["verified"] is True
    assert payload_of(client.get(f"{_PREFIX}/jobs/{job['id']}", headers=admin))["status"] == (
        "canceled"
    )
    after_pool = payload_of(client.get(f"{_PREFIX}/pools/{pool['id']}", headers=admin))
    assert after_pool["used_gpu"] == 0


def test_agent_capacity_and_alert_report_actions_create_real_documents(
    client: TestClient, admin: dict[str, str]
) -> None:
    customer_id = payload_of(client.get(f"{_PREFIX}/users/customer-options", headers=admin))[0][
        "id"
    ]
    fund_wallet(client, admin, customer_id)
    pool = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("agentdoc"),
                "pool_name": "Agent 单据测试池",
                "pool_type": "gpu",
                "total_gpu": 2,
            },
            headers=admin,
        )
    )
    job = payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={
                "pool_id": pool["id"],
                "job_type": "inference",
                "customer_id": customer_id,
                "gpu_num": 1,
                "time_limit_minutes": 30,
            },
            headers=admin,
        )
    )

    capacity = payload_of(
        client.post(
            f"{_PREFIX}/agent-tools/action-proposals",
            json={
                "action_type": "capacity_request",
                "target_ref": str(pool["id"]),
                "summary": "申请扩容 4 张 GPU",
                "reason": "资源池余量不足，依据扩容规则创建申请",
                "payload": {"requested_gpu": 4},
            },
            headers={**admin, "X-Agent-Scope": "capacity_action"},
        )
    )
    capacity_result = payload_of(
        client.post(
            f"{_PREFIX}/agent-actions/{capacity['id']}/confirm",
            json={"action_no": capacity["action_no"], "confirm": True},
            headers=admin,
        )
    )
    assert capacity_result["status"] == "submitted"
    assert capacity_result["result"]["document_type"] == "容量扩容申请"
    assert capacity_result["verification"]["status"] == "submitted"
    assert payload_of(client.get(f"{_PREFIX}/pools/{pool['id']}", headers=admin))["total_gpu"] == 2

    report = payload_of(
        client.post(
            f"{_PREFIX}/alert-reports",
            json={"job_id": job["id"], "content": "集成测试报障现象"},
            headers=admin,
        )
    )
    rejection = payload_of(
        client.post(
            f"{_PREFIX}/agent-tools/action-proposals",
            json={
                "action_type": "alert_report_reject",
                "target_ref": str(report["id"]),
                "summary": "驳回测试报障",
                "reason": "报障信息不足以证明设备故障",
                "payload": {"reason": "请补充设备编码和故障时间"},
            },
            headers={**admin, "X-Agent-Scope": "alert"},
        )
    )
    rejected = payload_of(
        client.post(
            f"{_PREFIX}/agent-actions/{rejection['id']}/confirm",
            json={"action_no": rejection["action_no"], "confirm": True},
            headers=admin,
        )
    )
    assert rejected["status"] == "succeeded"
    report_after = payload_of(
        client.get(
            f"{_PREFIX}/alert-reports",
            params={"job_id": job["id"]},
            headers=admin,
        )
    )["items"][0]
    assert report_after["status"] == "rejected"


def test_agent_action_cannot_target_another_customers_job(
    client: TestClient, admin: dict[str, str]
) -> None:
    owner_id = payload_of(client.get(f"{_PREFIX}/users/customer-options", headers=admin))[0]["id"]
    fund_wallet(client, admin, owner_id)
    pool = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("agentacl"),
                "pool_name": "Agent 权限测试池",
                "pool_type": "gpu",
                "total_gpu": 2,
            },
            headers=admin,
        )
    )
    job = payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={
                "pool_id": pool["id"],
                "job_type": "training",
                "customer_id": owner_id,
                "gpu_num": 1,
                "time_limit_minutes": 30,
            },
            headers=admin,
        )
    )
    registered = client.post(
        f"{_PREFIX}/auth/register",
        json={
            "username": code("otheragent"),
            "password": "ITest#Agent-2026",
            "confirm_password": "ITest#Agent-2026",
            "real_name": "其他客户",
        },
    )
    other_headers = {
        "Authorization": f"Bearer {registered.json()['data']['access_token']}",
        "X-Agent-Scope": "job",
    }
    denied = client.post(
        f"{_PREFIX}/agent-tools/action-proposals",
        json={
            "action_type": "job_cancel",
            "target_ref": job["job_no"],
            "summary": "越权取消",
            "reason": "验证数据作用域",
            "payload": {},
        },
        headers=other_headers,
    )
    assert denied.status_code == 404
    assert denied.json()["code"] == 10004
    assert payload_of(client.get(f"{_PREFIX}/jobs/{job['id']}", headers=admin))["status"] == (
        "running"
    )
