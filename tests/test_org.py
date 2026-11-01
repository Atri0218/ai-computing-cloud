"""机构档案与成员归属测试。

这块最值得钉住的是**档案与归属的分界**：
- 机构是真实一张表（t_org），不再是前端按 t_user.org_id 聚出来的假分组；
- 编码是归属的锚点，PATCH 不开放改码，改一次就会让历史归属指向错行；
- 机构下还有人时删除必须挡住——否则那几个人在机构页上凭空消失，
  而他们的 org_id 仍指向一条不存在的档案；
- org_id 上没有数据库外键（存量行会挡住加约束的那次迁移），所以"填了个不存在的机构"
  只能靠服务层校验，这一条必须在真路由上验，不然它就是个永远查不到档案的孤儿归属。

库隔离口径与 tests/test_mandatory_items.py 一致（``ai_cloud_test`` + itest 前缀）。
"""

from __future__ import annotations

from typing import Any

import pytest
from app.main import create_app
from app.models import Org, User
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.engine import Engine

from tests.test_mandatory_items import (  # noqa: F401
    admin,
    client,
    code,
    login,
    payload_of,
    schema,
)

_PREFIX = "/api/v1"
PW = "ITest#Org-2026"


@pytest.fixture(scope="module", autouse=True)
def _archive_dangling_members(schema: Engine) -> None:
    """把指向不存在档案的 org_id 清成无机构。

    机构表是后加的：t_org 建起来之前，测试库里的用户 org_id 手填成 1，而新表自增 id
    正好从 1 开始。不清这一下，删除用例会把上一轮的僵尸成员当成本机构还有人的证据，
    报出一个和机构功能无关的 409。
    """
    with schema.begin() as conn:
        conn.execute(
            update(User)
            .where(User.org_id.is_not(None), User.org_id.not_in(select(Org.id)))
            .values(org_id=None)
        )


def _new_org(
    client: TestClient, admin: dict[str, str], name: str = "集成测试机构"
) -> dict[str, Any]:
    return payload_of(
        client.post(
            f"{_PREFIX}/orgs",
            json={"org_code": code("org"), "name": name, "description": "机构用例专用"},
            headers=admin,
        )
    )


def _new_user(
    client: TestClient, admin: dict[str, str], org_id: int | None = None
) -> dict[str, Any]:
    return payload_of(
        client.post(
            f"{_PREFIX}/users",
            json={
                "username": code("usr"),
                "password": PW,
                "real_name": "机构用例成员",
                "role": "customer",
                "org_id": org_id,
            },
            headers=admin,
        )
    )


def test_org_crud_roundtrip(client: TestClient, admin: dict[str, str]) -> None:
    """新建 → 列表 → 详情 → 改名 → 删除 → 删除后 404。"""
    created = _new_org(client, admin)
    oid = created["id"]
    assert created["member_count"] == 0, "新机构不该一建出来就带成员"
    assert created["created_at"], "档案要有创建时间，机构页按它排序"

    rows = payload_of(client.get(f"{_PREFIX}/orgs", headers=admin))
    hit = next((row for row in rows if row["id"] == oid), None)
    assert hit is not None and hit["org_code"] == created["org_code"], "列表必须能查到刚建的机构"

    assert payload_of(client.get(f"{_PREFIX}/orgs/{oid}", headers=admin))["name"] == created["name"]

    renamed = payload_of(
        client.patch(f"{_PREFIX}/orgs/{oid}", json={"name": "集成测试机构改名"}, headers=admin)
    )
    assert renamed["name"] == "集成测试机构改名"
    assert renamed["description"] == created["description"], "PATCH 没带的字段不能被清成空串"

    assert client.delete(f"{_PREFIX}/orgs/{oid}", headers=admin).status_code == 204
    gone = client.get(f"{_PREFIX}/orgs/{oid}", headers=admin)
    assert gone.status_code == 404
    assert gone.json()["code"] == 10004


def test_org_code_is_not_editable(client: TestClient, admin: dict[str, str]) -> None:
    """改码这条路要从接口契约上堵死，而不是只在服务里忽略。"""
    created = _new_org(client, admin)
    oid = created["id"]

    patched = payload_of(
        client.patch(
            f"{_PREFIX}/orgs/{oid}",
            json={"org_code": "ORG-HACKED", "name": created["name"]},
            headers=admin,
        )
    )
    assert patched["org_code"] == created["org_code"], "PATCH 竟能改机构编码"

    props = create_app().openapi()["components"]["schemas"]["OrgUpdate"]["properties"]
    assert "org_code" not in props, "OrgUpdate 又长回了 org_code 字段"


def test_duplicate_org_code_conflicts(client: TestClient, admin: dict[str, str]) -> None:
    """编码唯一：两条同码档案会让"按编码归位"的脚本随机命中一条。"""
    created = _new_org(client, admin)
    dup = client.post(
        f"{_PREFIX}/orgs",
        json={"org_code": created["org_code"], "name": "重码机构"},
        headers=admin,
    )
    assert dup.status_code == 409, dup.text
    assert dup.json()["code"] == 10009
    assert created["org_code"] in dup.json()["message"]


@pytest.mark.parametrize("payload", [{"name": "一"}, {"org_code": "x"}, {"name": ""}])
def test_org_validation_is_422(
    client: TestClient, admin: dict[str, str], payload: dict[str, str]
) -> None:
    body = {"org_code": code("org"), "name": "集成测试机构", "description": ""} | payload
    rejected = client.post(f"{_PREFIX}/orgs", json=body, headers=admin)
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["code"] == 10002


def test_delete_with_members_is_blocked(client: TestClient, admin: dict[str, str]) -> None:
    """有人就删不掉，移出之后才放行——顺带证明"移成员"走的确实是用户接口。"""
    org = _new_org(client, admin)
    other = _new_org(client, admin, name="接盘机构")
    user = _new_user(client, admin, org_id=org["id"])

    assert payload_of(client.get(f"{_PREFIX}/orgs/{org['id']}", headers=admin))["member_count"] == 1

    blocked = client.delete(f"{_PREFIX}/orgs/{org['id']}", headers=admin)
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["code"] == 10009
    assert "1 名成员" in blocked.json()["message"], "拒绝原因要说清挡住的是几个人"

    payload_of(
        client.patch(f"{_PREFIX}/users/{user['id']}", json={"org_id": other["id"]}, headers=admin)
    )
    assert client.delete(f"{_PREFIX}/orgs/{org['id']}", headers=admin).status_code == 204
    assert (
        payload_of(client.get(f"{_PREFIX}/orgs/{other['id']}", headers=admin))["member_count"] == 1
    )


def test_dangling_org_id_is_rejected(client: TestClient, admin: dict[str, str]) -> None:
    """org_id 没有外键，孤儿归属只能在这里拦：放过去就是机构页上一个查不到档案的 ID。"""
    dangling = client.post(
        f"{_PREFIX}/users",
        json={"username": code("usr"), "password": PW, "role": "customer", "org_id": 999_999_999},
        headers=admin,
    )
    assert dangling.status_code == 404, dangling.text
    assert dangling.json()["code"] == 10004

    user = _new_user(client, admin)
    moved = client.patch(
        f"{_PREFIX}/users/{user['id']}", json={"org_id": 999_999_999}, headers=admin
    )
    assert moved.status_code == 404, moved.text

    # None 是"移出机构"，合法，不能被存在性校验一起挡掉
    cleared = payload_of(
        client.patch(f"{_PREFIX}/users/{user['id']}", json={"org_id": None}, headers=admin)
    )
    assert cleared["org_id"] is None


def test_org_keyword_matches_code_name_description(
    client: TestClient, admin: dict[str, str]
) -> None:
    org = _new_org(client, admin, name="智驾视觉实验室")
    for keyword in (org["org_code"], "智驾视觉", "机构用例专用"):
        rows = payload_of(client.get(f"{_PREFIX}/orgs", params={"keyword": keyword}, headers=admin))
        assert org["id"] in [row["id"] for row in rows], f"关键字 {keyword} 没命中"
    assert not payload_of(
        client.get(f"{_PREFIX}/orgs", params={"keyword": code("none")}, headers=admin)
    ), "关键字未命中时应返回空列表而不是全表"


def test_customer_cannot_read_orgs(client: TestClient, admin: dict[str, str]) -> None:
    """机构档案里是客户单位名称与说明，属系统管理侧数据：客户连读都不给。"""
    headers = login(client, "itest_customer", "ITest#Cust-2026")
    assert client.get(f"{_PREFIX}/orgs", headers=headers).status_code == 403
    assert (
        client.post(
            f"{_PREFIX}/orgs", json={"org_code": code("org"), "name": "越权机构"}, headers=headers
        ).status_code
        == 403
    )
