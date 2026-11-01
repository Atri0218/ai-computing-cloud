"""报障工单与分诊测试：客户只描述现象，运维定性，告警单向生成。

这块最值得钉住的是**方向的单向性**和**字段的所有权**：
- 客户报障入参里没有 alert_type / level / device_id（用 OpenAPI 结构钉住，改一行字段
  就会红），运维分诊时才填；
- 分诊必须"建告警 + 回写工单"一起成或一起不成，出现孤儿告警就是账实不符；
- 驳回不生成告警，否则未闭环告警数被"不是故障的报障"灌水；
- 客户角色没有 alert:view，只有 alert:report，所以读侧隔离只能在 service 里锁，
  这一条必须在真路由上验（前端传别人的 customer_id 也拿不到行）。

库隔离口径与 tests/test_mandatory_items.py 一致（``ai_cloud_test`` + itest 前缀）。
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.test_mandatory_items import (  # noqa: F401
    admin,
    client,
    code,
    fund_wallet,
    login,
    payload_of,
    schema,
)

_PREFIX = "/api/v1"
PW = "ITest#Rpt-2026"


def _new_user(
    client: TestClient, admin: dict[str, str], role: str, label: str
) -> tuple[int, dict[str, str]]:
    """建一个用例专用的 ops/scheduler/customer 账号并登录，返回 (id, token 头)。"""
    username = code(label)
    user_id = payload_of(
        client.post(
            f"{_PREFIX}/users",
            json={
                "username": username,
                "password": PW,
                "real_name": f"报障用例{label}",
                "role": role,
            },
            headers=admin,
        )
    )["id"]
    return user_id, login(client, username, PW)


def _device(client: TestClient, admin: dict[str, str]) -> dict[str, Any]:
    return payload_of(
        client.post(
            f"{_PREFIX}/devices",
            json={
                "device_code": code("rptdev").upper(),
                "device_type": "server",
                "status": "running",
            },
            headers=admin,
        )
    )


def _job(client: TestClient, admin: dict[str, str], customer_id: int) -> dict[str, Any]:
    """给用例建一条真实任务：报障必须挂在真任务上，客户入口就是任务详情页。"""
    pool_id = payload_of(
        client.post(
            f"{_PREFIX}/pools",
            json={
                "pool_code": code("rptpool"),
                "pool_name": "报障测试池",
                "pool_type": "hybrid",
                "total_gpu": 4,
                "total_cpu": 32,
            },
            headers=admin,
        )
    )["id"]
    fund_wallet(client, admin, customer_id)
    return payload_of(
        client.post(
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
    )


def _report(client: TestClient, headers: dict[str, str], job_id: int, text: str) -> dict[str, Any]:
    return payload_of(
        client.post(
            f"{_PREFIX}/alert-reports", json={"job_id": job_id, "content": text}, headers=headers
        )
    )


def _open_count(client: TestClient, headers: dict[str, str]) -> int:
    return payload_of(client.get(f"{_PREFIX}/alerts/stats", headers=headers))["open_count"]


def _triage(
    client: TestClient,
    headers: dict[str, str],
    report_id: int,
    device_id: int,
    *,
    alert_type: str = "load",
    level: str = "critical",
    note: str | None = None,
) -> Any:
    return client.patch(
        f"{_PREFIX}/alert-reports/{report_id}/triage",
        json={"device_id": device_id, "alert_type": alert_type, "level": level, "note": note},
        headers=headers,
    )


# ------------------------------ 字段所有权 ------------------------------
def test_report_create_only_takes_job_and_phenomenon(client: TestClient) -> None:
    """入参结构钉住"客户不能定性与定级"：多一个字段就该红。"""
    schema_def = client.get("/openapi.json").json()["components"]["schemas"]["AlertReportCreate"]
    assert set(schema_def["properties"]) == {"job_id", "content"}, (
        "报障入参只能有 job_id + content，类型/级别/设备属于分诊"
    )


# ------------------------------ 全链路 ------------------------------
def test_report_triage_generates_one_alert_with_operator_verdict(
    client: TestClient, admin: dict[str, str]
) -> None:
    """客户报障 -> 运维分诊 -> 告警台账多一条，且定性取自运维而不是客户。"""
    customer_id, customer = _new_user(client, admin, "customer", "cust")
    ops_id, ops = _new_user(client, admin, "operator", "ops")
    job = _job(client, admin, customer_id)
    device = _device(client, admin)
    text = "训练到一半 loss 不再下降，怀疑节点异常"

    report = _report(client, customer, job["id"], text)
    assert report["status"] == "pending"
    assert report["job_no"] == job["job_no"], "列表要回显任务编号，不是内部 id"
    assert report["customer_name"] == "报障用例cust"
    assert report["alert"] is None

    before = _open_count(client, admin)
    response = _triage(client, ops, report["id"], device["id"], note="已定位到节点负载打满")
    done = payload_of(response)

    assert done["status"] == "triaged"
    assert done["device_code"] == device["device_code"]
    assert done["handler_id"] == ops_id, "分诊人由后端取当前登录用户"
    assert done["alert"]["alert_type"] == "load"
    assert done["alert"]["level"] == "critical"
    assert done["alert"]["status"] == "open"

    assert _open_count(client, admin) == before + 1, "一条报障恰好生成一条未闭环告警"
    alerts = payload_of(client.get(f"{_PREFIX}/alerts", params={"page_size": 50}, headers=admin))
    row = next(item for item in alerts["items"] if item["id"] == done["alert"]["id"])
    assert job["job_no"] in row["content"], "告警内容要能回到是哪条任务"
    assert text in row["content"], "客户描述的现象要原样进告警，别只剩一个类型标签"
    assert row["device_code"] == device["device_code"]

    # 客户侧回显：处理结果（谁、说了什么、生成了什么告警）在同一张任务详情里能看到
    mine = payload_of(
        client.get(f"{_PREFIX}/alert-reports", params={"job_id": job["id"]}, headers=customer)
    )["items"][0]
    assert mine["status"] == "triaged"
    assert mine["handle_note"] == "已定位到节点负载打满"
    assert mine["handler_name"] == "报障用例ops"


# ------------------------------ 重复与状态机 ------------------------------
def test_duplicate_pending_report_is_rejected_then_allowed_after_triage(
    client: TestClient, admin: dict[str, str]
) -> None:
    """同任务只留一条待办；分诊完成后可以再报，别把任务永久锁死。"""
    customer_id, customer = _new_user(client, admin, "customer", "dup")
    _, ops = _new_user(client, admin, "operator", "dupops")
    job = _job(client, admin, customer_id)
    device = _device(client, admin)

    report = _report(client, customer, job["id"], "第一次报障")
    second = client.post(
        f"{_PREFIX}/alert-reports",
        json={"job_id": job["id"], "content": "第二次报障"},
        headers=customer,
    )
    assert second.status_code == 409, "待分诊期间重复报障必须撞 409"
    assert job["job_no"] in second.json()["message"], "文案要指出是哪条任务已经报过"

    payload_of(_triage(client, ops, report["id"], device["id"]))
    again = _report(client, customer, job["id"], "分诊完又出问题，再报一次")
    assert again["status"] == "pending"


@pytest.mark.parametrize("action", ["triage", "reject"])
def test_terminal_report_cannot_be_reprocessed(
    client: TestClient, admin: dict[str, str], action: str
) -> None:
    """终态不重开、不覆盖：留痕（handler_id / alert_id）被擦掉就等于没有台账。"""
    customer_id, customer = _new_user(client, admin, "customer", "final")
    _, ops = _new_user(client, admin, "operator", "finalops")
    job = _job(client, admin, customer_id)
    device = _device(client, admin)

    report = _report(client, customer, job["id"], "已被处理过的报障")
    payload_of(_triage(client, ops, report["id"], device["id"]))

    if action == "triage":
        response = _triage(client, ops, report["id"], device["id"], alert_type="temp")
    else:
        response = client.patch(
            f"{_PREFIX}/alert-reports/{report['id']}/reject",
            json={"reason": "想改成驳回"},
            headers=ops,
        )
    assert response.status_code == 409, f"终态工单不能再 {action}"
    assert "triaged" in response.json()["message"]


def test_reject_creates_no_alert(client: TestClient, admin: dict[str, str]) -> None:
    """驳回不进告警台账：不构成故障的报障灌进 open_count，看板就不说实话了。"""
    customer_id, customer = _new_user(client, admin, "customer", "rej")
    _, ops = _new_user(client, admin, "operator", "rejops")
    job = _job(client, admin, customer_id)

    report = _report(client, customer, job["id"], "结果看起来不太对")
    before = _open_count(client, admin)
    done = payload_of(
        client.patch(
            f"{_PREFIX}/alert-reports/{report['id']}/reject",
            json={"reason": "属正常收敛现象，未构成设备故障"},
            headers=ops,
        )
    )
    assert done["status"] == "rejected"
    assert done["alert"] is None
    assert done["device_id"] is None, "驳回时不该替客户认定设备"
    assert done["handle_note"] == "属正常收敛现象，未构成设备故障"
    assert _open_count(client, admin) == before


# ------------------------------ 越权与隔离 ------------------------------
def test_customer_cannot_report_another_customer_job(
    client: TestClient, admin: dict[str, str]
) -> None:
    """报别人名下的任务按「不存在」拒：报障接口不能是探测他人 job_id 的手段。"""
    owner_id, _ = _new_user(client, admin, "customer", "own")
    _, intruder = _new_user(client, admin, "customer", "intrude")
    job = _job(client, admin, owner_id)

    response = client.post(
        f"{_PREFIX}/alert-reports",
        json={"job_id": job["id"], "content": "别人的任务"},
        headers=intruder,
    )
    assert response.status_code == 404, response.text
    assert response.json()["code"] == 10004
    # 归属由任务派生：intruder 自己名下没有任何报障记录，而后台角色看得到真实主人
    assert payload_of(client.get(f"{_PREFIX}/alert-reports", headers=intruder))["total"] == 0


def test_report_list_is_locked_to_the_customer(client: TestClient, admin: dict[str, str]) -> None:
    """客户身份看不到别人的工单，即使把别人的 customer_id 塞进查询参数。"""
    mine_id, mine = _new_user(client, admin, "customer", "lock")
    _, other = _new_user(client, admin, "customer", "locked")
    job = _job(client, admin, mine_id)
    report = _report(client, mine, job["id"], "只有我看得到的报障")

    peek = payload_of(
        client.get(f"{_PREFIX}/alert-reports", params={"customer_id": mine_id}, headers=mine)
    )
    assert any(item["id"] == report["id"] for item in peek["items"])

    as_other = payload_of(
        client.get(f"{_PREFIX}/alert-reports", params={"customer_id": mine_id}, headers=other)
    )
    assert as_other["items"] == [], "别人的 customer_id 参数必须被 customer_scope 覆盖掉"

    # 关键字同样受隔离：命中别人工单的内容也拿不到行
    hit = payload_of(
        client.get(f"{_PREFIX}/alert-reports", params={"keyword": "只有我"}, headers=mine)
    )
    assert [item["id"] for item in hit["items"]] == [report["id"]]
    miss = payload_of(
        client.get(f"{_PREFIX}/alert-reports", params={"keyword": "只有我"}, headers=other)
    )
    assert miss["total"] == 0


@pytest.mark.parametrize("action", ["triage", "reject"])
def test_scheduler_reads_reports_but_cannot_triage(
    client: TestClient, admin: dict[str, str], action: str
) -> None:
    """调度员有 alert:report（看得到待办）但没有 alert:handle（改不了定性）。"""
    customer_id, customer = _new_user(client, admin, "customer", "sch")
    _, scheduler = _new_user(client, admin, "scheduler", "schops")
    job = _job(client, admin, customer_id)
    device = _device(client, admin)
    report = _report(client, customer, job["id"], "调度员看得见的报障")

    listed = payload_of(
        client.get(f"{_PREFIX}/alert-reports", params={"status": "pending"}, headers=scheduler)
    )
    assert report["id"] in [item["id"] for item in listed["items"]], "调度员应能浏览待办"

    if action == "triage":
        response = _triage(client, scheduler, report["id"], device["id"])
    else:
        response = client.patch(
            f"{_PREFIX}/alert-reports/{report['id']}/reject",
            json={"reason": "调度员想驳回"},
            headers=scheduler,
        )
    assert response.status_code == 403, f"调度员不能 {action}"
    assert response.json()["code"] == 10003

    after = payload_of(
        client.get(f"{_PREFIX}/alert-reports", params={"job_id": job["id"]}, headers=admin)
    )["items"][0]
    assert after["status"] == "pending", "被拒的分诊不能留下半个改动"
