"""内置调度器测试：提交即自动起调、到期自动结单、排队自动顶上。

两种口径：
- 服务级用例直接驱动 ``ComputeJobService.sweep(now=...)``。"到期"必须靠传一个未来时刻
  来模拟，等真实的 60 分钟不可能进 CI；
- 接口级用例复用必过项测试的 ``client`` / ``admin`` 夹具，证明客户提交之后确实不再需要
  管理员点一次"置为运行中"，以及运维手动触发入口的权限。

库隔离口径与 tests/test_mandatory_items.py 完全一致（``<db_name>_test`` + itest 前缀），
演示库 ai_cloud 一行都不会被碰到。断言一律落在"这条任务/这个池"上而不是扫描计数上：
测试库里的任务是各用例累积的，计数只保证下界。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from app.core.config import get_settings
from app.db.uow import UnitOfWork
from app.models.compute_job import ComputeJob
from app.schemas.job import JobSubmitIn
from app.schemas.pool import ResourcePoolCreate
from app.services import compute_job as job_module
from app.services.billing import job_window_hours, prepaid_amount
from app.services.compute_job import ComputeJobService
from app.services.resource_pool import ResourcePoolService
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

# 复用必过项测试的建库夹具与工具函数：同一套 ai_cloud_test、同一批 itest 账号。
# client / admin / schema 是被 import 进来的 pytest 夹具，不是普通函数。
from tests.test_mandatory_items import (  # noqa: F401
    CUSTOMER_PW,
    CUSTOMER_USER,
    TEST_ASYNC_URL,
    TEST_WALLET_BALANCE,
    admin,
    client,
    code,
    login,
    payload_of,
    schema,
)

_PREFIX = get_settings().api_v1_prefix
settings = get_settings()


@pytest.fixture()
def factory(schema) -> Iterator[async_sessionmaker[AsyncSession]]:
    """服务级会话工厂：与接口用例打同一个测试库，但要拿到工厂才能直接调 sweep(now=...)。"""
    engine = create_async_engine(TEST_ASYNC_URL, poolclass=NullPool)
    try:
        yield async_sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    finally:
        engine.sync_engine.dispose()


async def _new_pool(f: async_sessionmaker[AsyncSession], gpu: int = 8, cpu: int = 64) -> int:
    async with f() as session:
        pool = await ResourcePoolService(UnitOfWork(session)).create_pool(
            ResourcePoolCreate(
                pool_code=code("schedpool"),
                pool_name="调度测试池",
                pool_type="hybrid",
                total_gpu=gpu,
                total_cpu=cpu,
            )
        )
        return pool.id


async def _customer_id(f: async_sessionmaker[AsyncSession]) -> int:
    async with f() as session:
        user = await UnitOfWork(session).users.get_by_username(CUSTOMER_USER)
        assert user is not None, "ai_cloud_test 里缺 itest_customer，schema 夹具失效"
        return user.id


async def _submit(
    f: async_sessionmaker[AsyncSession],
    *,
    customer_id: int,
    pool_id: int,
    minutes: int,
    gpu: int = 2,
    cpu: int = 8,
):
    async with f() as session:
        return await ComputeJobService(UnitOfWork(session)).submit(
            JobSubmitIn(
                job_type="training",
                customer_id=customer_id,
                pool_id=pool_id,
                gpu_num=gpu,
                cpu_num=cpu,
                time_limit_minutes=minutes,
            )
        )


async def _sweep(f: async_sessionmaker[AsyncSession], now: datetime | None = None):
    async with f() as session:
        return await ComputeJobService(UnitOfWork(session)).sweep(now)


async def _snapshot(
    f: async_sessionmaker[AsyncSession], job_id: int, pool_id: int
) -> tuple[str, int, int, datetime | None]:
    """读回 (任务状态, 池已用 GPU, 池已用 CPU, end_time)。

    只返回标量：会话一关闭实体就 detach，此时再取属性会按配置隐式刷新并抛错。
    """
    async with f() as session:
        uow = UnitOfWork(session)
        job: ComputeJob = await uow.jobs.get_or_raise(job_id, "任务")
        pool = await uow.pools.get_or_raise(pool_id, "资源池")
        return job.status, pool.used_gpu, pool.used_cpu, job.end_time


async def _queue_item(f: async_sessionmaker[AsyncSession], job_id: int):
    """取队列视图里这一条，用来验前端实际读到的时长。"""
    async with f() as session:
        items = await ComputeJobService(UnitOfWork(session)).queue()
        return next(item for item in items if item.id == job_id)


# --------------------- 接口口径：提交后不需要管理员确认 ---------------------


def test_submit_starts_job_without_admin_action(client: TestClient, admin: dict[str, str]) -> None:
    """POST /jobs 直接返回 running + 开始时间：这就是"不用再手动置运行中"的验收点。"""
    pid = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("apool"),
                "pool_name": "接口测试池",
                "pool_type": "hybrid",
                "total_gpu": 8,
                "total_cpu": 64,
            },
            headers=admin,
        )
    )["id"]
    options = payload_of(client.get(f"{_PREFIX}/users/customer-options", headers=admin))
    customer_id = options[0]["id"]

    job = payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={
                "job_type": "training",
                "customer_id": customer_id,
                "pool_id": pid,
                "gpu_num": 2,
                "cpu_num": 8,
                "time_limit_minutes": 30,
            },
            headers=admin,
        )
    )
    assert job["status"] == "running", "任务应提交即起调，而不是停在 queued 等人工确认"
    assert job["start_time"] is not None
    assert job["time_limit_minutes"] == 30
    assert job["expected_end_time"] is not None
    # 费用按真实时长口径：2 卡 × 0.5 小时 × 25 元/卡时，且这一笔是从余额里扣的
    assert Decimal(str(job["paid_amount"])) == Decimal("25.00")
    assert job["order_no"], "提交即出单，响应里要能直接看到订单号"
    assert Decimal(str(job["balance_after"])) < TEST_WALLET_BALANCE

    pool = payload_of(client.get(f"{_PREFIX}/pools/{pid}", headers=admin))
    assert pool["used_gpu"] == 2, "起调即占用，池的已用量要同步体现"

    queue = payload_of(client.get(f"{_PREFIX}/jobs/queue", headers=admin))
    item = next(row for row in queue if row["id"] == job["id"])
    assert 1740 < item["remain_seconds"] <= 1800, "队列要能给出倒计时，前端才显示得出剩余时长"
    assert item["run_seconds"] is not None and item["run_seconds"] <= 30, (
        "刚起调的任务不该显示已运行很久"
    )

    # 手动触发调度是运维动作：客户不能靠它推进别人的任务
    customer = login(client, CUSTOMER_USER, CUSTOMER_PW)
    assert client.post(f"{_PREFIX}/jobs/scheduler/run", headers=customer).status_code == 403


def test_manual_sweep_endpoint_returns_counts(client: TestClient, admin: dict[str, str]) -> None:
    """POST /jobs/scheduler/run 返回本轮计数，供运维确认后台循环是否真的在跑。"""
    report = payload_of(client.post(f"{_PREFIX}/jobs/scheduler/run", headers=admin))
    assert set(report) == {"finished", "started"}


def test_admin_can_hold_and_resume_running_job_as_real_queue(
    client: TestClient, admin: dict[str, str]
) -> None:
    """暂停是显式业务动作：释放资源、保持 queued、调度器跳过，恢复后重新占用。"""
    pool = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("holdpool"),
                "pool_name": "暂停调度测试池",
                "pool_type": "gpu",
                "total_gpu": 2,
            },
            headers=admin,
        )
    )
    customer_id = payload_of(client.get(f"{_PREFIX}/users/customer-options", headers=admin))[0][
        "id"
    ]
    job = payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={
                "pool_id": pool["id"],
                "job_type": "training",
                "customer_id": customer_id,
                "gpu_num": 2,
                "time_limit_minutes": 30,
            },
            headers=admin,
        )
    )
    assert job["status"] == "running"

    held = payload_of(
        client.post(
            f"{_PREFIX}/jobs/{job['id']}/hold",
            json={"reason": "等待客户确认新的训练参数"},
            headers=admin,
        )
    )
    assert held["status"] == "queued"
    assert held["queue_hold"] is True
    assert held["queue_hold_reason"] == "等待客户确认新的训练参数"
    assert payload_of(client.get(f"{_PREFIX}/pools/{pool['id']}", headers=admin))["used_gpu"] == 0

    client.post(f"{_PREFIX}/jobs/scheduler/run", headers=admin)
    after_sweep = payload_of(client.get(f"{_PREFIX}/jobs/{job['id']}", headers=admin))
    assert after_sweep["status"] == "queued"
    assert after_sweep["queue_hold"] is True

    queued = payload_of(client.get(f"{_PREFIX}/jobs/queue", headers=admin))
    row = next(item for item in queued if item["id"] == job["id"])
    assert row["queue_hold"] is True
    assert row["queue_hold_reason"] == "等待客户确认新的训练参数"

    resumed = payload_of(client.post(f"{_PREFIX}/jobs/{job['id']}/resume", headers=admin))
    assert resumed["status"] == "running"
    assert resumed["queue_hold"] is False
    assert payload_of(client.get(f"{_PREFIX}/pools/{pool['id']}", headers=admin))["used_gpu"] == 2


def test_held_job_can_migrate_to_another_pool(client: TestClient, admin: dict[str, str]) -> None:
    """迁移只接受暂停任务，真实占用从目标池扣减，原池保持已释放。"""
    source = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("migrate-src"),
                "pool_name": "迁移源池",
                "pool_type": "gpu",
                "total_gpu": 2,
            },
            headers=admin,
        )
    )
    target = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("migrate-dst"),
                "pool_name": "迁移目标池",
                "pool_type": "gpu",
                "total_gpu": 4,
            },
            headers=admin,
        )
    )
    customer_id = payload_of(client.get(f"{_PREFIX}/users/customer-options", headers=admin))[0][
        "id"
    ]
    job = payload_of(
        client.post(
            f"{_PREFIX}/jobs",
            json={
                "pool_id": source["id"],
                "job_type": "training",
                "customer_id": customer_id,
                "gpu_num": 2,
                "time_limit_minutes": 30,
            },
            headers=admin,
        )
    )
    payload_of(
        client.post(
            f"{_PREFIX}/jobs/{job['id']}/hold",
            json={"reason": "等待迁移到空闲资源池"},
            headers=admin,
        )
    )
    migrated = payload_of(
        client.post(
            f"{_PREFIX}/jobs/{job['id']}/migrate",
            json={"target_pool_id": target["id"]},
            headers=admin,
        )
    )
    assert migrated["status"] == "running"
    assert migrated["queue_hold"] is False
    assert migrated["pool_id"] == target["id"]
    assert payload_of(client.get(f"{_PREFIX}/pools/{source['id']}", headers=admin))["used_gpu"] == 0
    assert payload_of(client.get(f"{_PREFIX}/pools/{target['id']}", headers=admin))["used_gpu"] == 2


# --------------------- 服务口径：到期结单与排队起调 ---------------------


async def test_expired_job_is_settled_and_quota_released(factory) -> None:
    """时间截止 -> succeeded，算力按提交时的预占原数归还。"""
    pool_id = await _new_pool(factory)
    customer_id = await _customer_id(factory)
    submitted = await _submit(factory, customer_id=customer_id, pool_id=pool_id, minutes=30)

    status, used_gpu, used_cpu, _ = await _snapshot(factory, submitted.id, pool_id)
    assert (status, used_gpu, used_cpu) == ("running", 2, 8)

    report = await _sweep(factory, now=submitted.start_time + timedelta(minutes=31))
    assert report.finished >= 1

    status, used_gpu, used_cpu, end_time = await _snapshot(factory, submitted.id, pool_id)
    assert status == "succeeded", "到期任务必须自动结单，不再等人工确认"
    assert (used_gpu, used_cpu) == (0, 0), "结单要把预占的算力还回去"
    assert end_time > submitted.start_time


async def test_job_within_time_limit_keeps_running(factory) -> None:
    """没到期的任务不能被扫描顺手结掉：否则跑一半的训练就没了。"""
    pool_id = await _new_pool(factory)
    customer_id = await _customer_id(factory)
    submitted = await _submit(factory, customer_id=customer_id, pool_id=pool_id, minutes=60)

    await _sweep(factory, now=submitted.start_time + timedelta(minutes=59))

    status, used_gpu, _, end_time = await _snapshot(factory, submitted.id, pool_id)
    assert (status, used_gpu, end_time) == ("running", 2, None)


async def test_queued_job_is_dispatched_without_double_reservation(
    factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """关开关时留下的 queued 行由扫描补上：只翻状态，不重复扣算力。"""
    monkeypatch.setattr(job_module.settings, "auto_schedule", False)
    pool_id = await _new_pool(factory)
    customer_id = await _customer_id(factory)
    submitted = await _submit(factory, customer_id=customer_id, pool_id=pool_id, minutes=30)

    status, used_gpu, _, _ = await _snapshot(factory, submitted.id, pool_id)
    assert (status, used_gpu) == ("queued", 2), "关掉自动起调时退回人工调度口径，但预占照旧"

    report = await _sweep(factory)
    assert report.started >= 1

    status, used_gpu, _, _ = await _snapshot(factory, submitted.id, pool_id)
    assert status == "running"
    assert used_gpu == 2, "起调不该再扣一次，否则池会显示得比实际更满"


async def test_time_limit_counts_from_dispatch_not_submit(
    factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """排队时间不算运行时长：时长从起调那一刻起算，与 start_time~end_time 的计费口径一致。"""
    monkeypatch.setattr(job_module.settings, "auto_schedule", False)
    pool_id = await _new_pool(factory)
    customer_id = await _customer_id(factory)
    submitted = await _submit(factory, customer_id=customer_id, pool_id=pool_id, minutes=20)

    dispatch_at = datetime(2026, 10, 25, 12, 0, 0)  # 提交时刻比它早，按提交起算这里就该结单了
    await _sweep(factory, now=dispatch_at)
    await _sweep(factory, now=dispatch_at + timedelta(minutes=19))
    status, _, _, end_time = await _snapshot(factory, submitted.id, pool_id)
    assert (status, end_time) == ("running", None), "起调后第 19 分钟不该被结单"

    await _sweep(factory, now=dispatch_at + timedelta(minutes=21))
    status, used_gpu, _, _ = await _snapshot(factory, submitted.id, pool_id)
    assert (status, used_gpu) == ("succeeded", 0)


async def test_queue_run_seconds_counts_from_dispatch(factory, monkeypatch) -> None:
    """队列页的"已运行"从起调时刻起算，不是从提交起算。

    把起调时刻回拨 20 分钟来模拟"排队很久才轮到"：这时已运行约 1200 秒，
    而按 created_at 算出的等待只有几秒。两个数一旦相等，就说明列名和内容分叉了
    ——页面写着"已运行"，给的却是"从提交到现在"。
    """
    monkeypatch.setattr(job_module.settings, "auto_schedule", False)
    pool_id = await _new_pool(factory)
    customer_id = await _customer_id(factory)
    submitted = await _submit(factory, customer_id=customer_id, pool_id=pool_id, minutes=60)

    item = await _queue_item(factory, submitted.id)
    assert (item.status, item.run_seconds) == ("queued", None), "未起调不该有已运行时长"
    assert item.wait_seconds >= 0

    await _sweep(factory, now=datetime.now() - timedelta(minutes=20))

    item = await _queue_item(factory, submitted.id)
    assert item.status == "running"
    assert 1140 <= item.run_seconds <= 1260, "已运行要从 start_time 算，与排队多久无关"
    assert item.run_seconds > item.wait_seconds


async def test_double_sweep_does_not_release_twice(factory) -> None:
    """重复扫描不能把还在跑的那份算力也扣掉。

    同池放一短一长两个任务：短任务到期结单后，池里应当只剩长任务的 2 卡。
    若终态行被再释放一次，used_gpu 会掉到 0（长任务还在跑却被算成空闲），
    这正是 clamp 到 0 之后看不出来的那种错。
    """
    pool_id = await _new_pool(factory)
    customer_id = await _customer_id(factory)
    short = await _submit(factory, customer_id=customer_id, pool_id=pool_id, minutes=10)
    await _submit(factory, customer_id=customer_id, pool_id=pool_id, minutes=600)

    await _sweep(factory, now=short.start_time + timedelta(minutes=11))
    status, used_gpu, _, _ = await _snapshot(factory, short.id, pool_id)
    assert (status, used_gpu) == ("succeeded", 2)

    await _sweep(factory, now=short.start_time + timedelta(minutes=16))
    status, used_gpu, used_cpu, _ = await _snapshot(factory, short.id, pool_id)
    assert (status, used_gpu, used_cpu) == ("succeeded", 2, 8), "终态行不能再次归还算力"


# --------------------- 时长口径 ---------------------


@pytest.mark.parametrize(
    ("minutes", "estimated_hours", "expected"),
    [
        (30, 8, 30),  # 显式分钟优先
        (0, 2, 120),  # 没给分钟则按预估小时折算
        (0, 0, settings.job_default_time_limit_minutes),  # 两者都没给用配置默认
    ],
)
def test_time_limit_resolution(minutes: int, estimated_hours: int, expected: int) -> None:
    payload = JobSubmitIn(
        job_type="training",
        customer_id=1,
        gpu_num=1,
        time_limit_minutes=minutes,
        estimated_hours=estimated_hours,
    )
    assert payload.time_limit_minutes == expected


def test_prepay_amount_uses_resolved_time_limit() -> None:
    """90 分钟就是 1.5 小时：预付扣款口径与时长口径必须是同一个数。

    这里不连数据库，只验算式——金额算错在余额上看不出来，只有对账时才暴露，
    所以把"卡数 × 小时 × 单价"这条式子单独钉住。
    """
    payload = JobSubmitIn(job_type="training", customer_id=1, gpu_num=2, time_limit_minutes=90)
    job = ComputeJob(
        job_no="JOBTEST",
        pool_id=1,
        job_type="training",
        customer_id=1,
        gpu_num=payload.gpu_num,
        cpu_num=1,
        time_limit_minutes=payload.time_limit_minutes,
    )
    assert job_window_hours(job) == Decimal("1.5")
    assert prepaid_amount(job) == (
        Decimal("2") * Decimal("1.5") * settings.gpu_unit_price
    ).quantize(Decimal("0.01"))


def test_default_time_limit_matches_model_column_default() -> None:
    """配置默认值必须等于列默认值/迁移回填值。

    不一致的话，存量行（迁移按 server_default 回填）与新行（按配置取值）会用两套时长，
    同一个池里的任务到期时间忽长忽短，排查时完全看不出是默认值分叉。
    """
    column = ComputeJob.__table__.c.time_limit_minutes
    assert column.default.arg == settings.job_default_time_limit_minutes
    assert column.server_default.arg == str(settings.job_default_time_limit_minutes)
    assert column.nullable is False
