"""配额分配集成测试：真接口、真鉴权、真数据库。

跑法：``.venv/Scripts/python.exe -m pytest tests/test_pool_quota.py -v``

这里钉住的是"配额是真分配"这件事本身：
- 分配后能在列表里查到（改造前只改池余量，客户归属直接丢掉）；
- 分配不再吃池的 used_gpu（改造前每分配一次池就永久变满）；
- 上限总和不能超过池容量，重复分配要 409；
- 任务提交受配额约束，额度不能调到已用以下，有活任务时不能回收。
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

# 复用必过项那套夹具（测试库、建表、双角色账号、充值、随机编码），
# 避免在这里复制 150 行基础设施；导进来的 fixture 会被 pytest 正常识别。
from tests.test_mandatory_items import (  # noqa: F401
    _PREFIX,
    admin,
    client,
    code,
    fund_wallet,
    payload_of,
    schema,
)


def _create_pool(
    client: TestClient,
    headers: dict[str, str],
    *,
    gpu: int = 8,
    cpu: int = 0,
    pool_type: str = "gpu",
) -> int:
    return payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("quota"),
                "pool_name": "配额测试池",
                "pool_type": pool_type,
                "total_gpu": gpu,
                "total_cpu": cpu,
            },
            headers=headers,
        )
    )["id"]


def _create_customer(client: TestClient, headers: dict[str, str]) -> int:
    return payload_of(
        client.post(
            f"{_PREFIX}/users",
            json={
                "username": code("qcust"),
                "password": "ITest#Cust-2026",
                "real_name": "配额测试客户",
                "role": "customer",
            },
            headers=headers,
        )
    )["id"]


def _allocate(
    client: TestClient,
    headers: dict[str, str],
    pool_id: int,
    customer_id: int,
    **limits: Any,
) -> Any:
    return client.post(
        f"{_PREFIX}/pools/quota",
        json={"pool_id": pool_id, "customer_id": customer_id, **limits},
        headers=headers,
    )


def _quota_page(
    client: TestClient, headers: dict[str, str], pool_id: int, customer_id: int | None = None
) -> Any:
    params: dict[str, Any] = {"pool_id": pool_id}
    if customer_id is not None:
        params["customer_id"] = customer_id
    return payload_of(client.get(f"{_PREFIX}/pools/quota", params=params, headers=headers))


def _submit_job(
    client: TestClient,
    headers: dict[str, str],
    pool_id: int,
    customer_id: int,
    gpu_num: int,
) -> Any:
    return client.post(
        f"{_PREFIX}/jobs",
        json={
            "pool_id": pool_id,
            "job_type": "training",
            "customer_id": customer_id,
            "gpu_num": gpu_num,
        },
        headers=headers,
    )


def test_quota_lifecycle_roundtrip(client: TestClient, admin: dict[str, str]) -> None:
    """分配 → 列表可查 → 调整 → 回收，全程不碰池的 used_gpu。"""
    pool_id = _create_pool(client, admin, gpu=8)
    customer_id = _create_customer(client, admin)

    created = payload_of(_allocate(client, admin, pool_id, customer_id, gpu_limit=4, cpu_limit=0))
    assert created["gpu_limit"] == 4 and created["gpu_used"] == 0
    assert created["gpu_available"] == 4
    assert created["pool_name"] == "配额测试池"
    assert created["note"] is None

    # 核心回归：分配是"设上限"，不是"扣余量"。改造前这一步会把 used_gpu 加上去，
    # 而且没有任何归还路径，池子越配越满。
    pool = payload_of(client.get(f"{_PREFIX}/pools/{pool_id}", headers=admin))
    assert pool["used_gpu"] == 0, "分配配额不应该改变资源池占用"

    page = _quota_page(client, admin, pool_id)
    assert page["total"] == 1, "分配出来的配额必须能在账本里查到"
    row = page["items"][0]
    assert row["customer_name"] == "配额测试客户", "客户名要回显，不能只给 ID"

    patched = payload_of(
        client.patch(
            f"{_PREFIX}/pools/quota/{created['id']}", json={"gpu_limit": 6}, headers=admin
        )
    )
    assert patched["gpu_limit"] == 6 and patched["gpu_available"] == 6

    assert client.delete(f"{_PREFIX}/pools/quota/{created['id']}", headers=admin).status_code == 204
    assert _quota_page(client, admin, pool_id)["total"] == 0, "回收后账本应为空"
    # 池占用仍为 0：回收也不该反向扣减（配额从未进过 used_gpu）
    assert payload_of(client.get(f"{_PREFIX}/pools/{pool_id}", headers=admin))["used_gpu"] == 0


def test_quota_rejects_duplicate_and_over_capacity(
    client: TestClient, admin: dict[str, str]
) -> None:
    """同一对（池, 客户）只能一条；所有配额之和不能超过池容量。"""
    pool_id = _create_pool(client, admin, gpu=8)
    first = _create_customer(client, admin)
    second = _create_customer(client, admin)

    payload_of(_allocate(client, admin, pool_id, first, gpu_limit=6))

    duplicate = _allocate(client, admin, pool_id, first, gpu_limit=1)
    assert duplicate.status_code == 409, duplicate.text
    assert "已有配额" in duplicate.json()["message"], "重复分配要引导去调整，而不是再开一行"

    # 6 已分出去，池总量 8，再要 4 就超了
    over = _allocate(client, admin, pool_id, second, gpu_limit=4)
    assert over.status_code == 409, over.text
    assert "容量" in over.json()["message"]

    # 正好用满剩余 2 卡是允许的（边界不能一起拦掉）
    payload_of(_allocate(client, admin, pool_id, second, gpu_limit=2))


def test_quota_rejects_cpu_over_capacity_on_pure_gpu_pool(
    client: TestClient, admin: dict[str, str]
) -> None:
    """GPU 池没有 CPU 总量，给它分 CPU 额度必须被容量校验挡住。"""
    pool_id = _create_pool(client, admin, gpu=8, cpu=0, pool_type="gpu")
    customer_id = _create_customer(client, admin)

    response = _allocate(client, admin, pool_id, customer_id, gpu_limit=1, cpu_limit=4)
    assert response.status_code == 409, response.text
    assert "CPU" in response.json()["message"]


def test_job_submit_respects_customer_quota(client: TestClient, admin: dict[str, str]) -> None:
    """池有余量但客户没额度时，提交要被拒；拒绝后池占用不能留下半个改动。"""
    pool_id = _create_pool(client, admin, gpu=8)
    customer_id = _create_customer(client, admin)
    fund_wallet(client, admin, customer_id)
    payload_of(_allocate(client, admin, pool_id, customer_id, gpu_limit=2))

    payload_of(_submit_job(client, admin, pool_id, customer_id, 2))

    rejected = _submit_job(client, admin, pool_id, customer_id, 1)
    assert rejected.status_code == 409, rejected.text
    message = rejected.json()["message"]
    assert "配额" in message and "已用 2" in message, f"文案要说清已用与上限，实际：{message}"

    pool = payload_of(client.get(f"{_PREFIX}/pools/{pool_id}", headers=admin))
    assert pool["used_gpu"] == 2, "被配额拦下的提交不能占用池资源"

    rows = _quota_page(client, admin, pool_id, customer_id)["items"]
    assert rows[0]["gpu_used"] == 2 and rows[0]["gpu_available"] == 0, "已用/剩余要按任务实时算"


def test_quota_cannot_shrink_below_usage_and_delete_while_active(
    client: TestClient, admin: dict[str, str]
) -> None:
    """额度不能调到已用以下；还有活任务时不能回收配额。"""
    pool_id = _create_pool(client, admin, gpu=8)
    customer_id = _create_customer(client, admin)
    fund_wallet(client, admin, customer_id)
    quota = payload_of(_allocate(client, admin, pool_id, customer_id, gpu_limit=4))
    payload_of(_submit_job(client, admin, pool_id, customer_id, 3))

    shrink = client.patch(
        f"{_PREFIX}/pools/quota/{quota['id']}", json={"gpu_limit": 2}, headers=admin
    )
    assert shrink.status_code == 409, shrink.text
    assert "已占用 3" in shrink.json()["message"]

    blocked = client.delete(f"{_PREFIX}/pools/quota/{quota['id']}", headers=admin)
    assert blocked.status_code == 409, blocked.text
    assert "结单" in blocked.json()["message"], "回收被拒时要给出可执行的下一步"
