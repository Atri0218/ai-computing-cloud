"""角色权限矩阵进库之后的规则：查库为准、立即生效、改不坏。

这批用例盯的是"矩阵变成数据"之后才存在的四种失败：

1. **只在导入期算一次**：如果 ``require_permissions`` 还在 import 时把角色算成闭包常量，
   页面保存成功、下一个请求仍旧 403，症状是"改了没生效，重启才认"；
2. **改完把自己锁死**：管理员把 ``system:user:manage`` 从 admin 摘掉，这个码同时管着
   用户管理和这张矩阵自己，摘掉之后没有任何角色能再改回来，只能连数据库救；
3. **部分播种**：表里只有一个角色的行时，"空表按默认矩阵兜底"这条规则失效，
   另外三个角色会一起变成 403，看起来像鉴权坏了；
4. **前端还在读镜像**：菜单与路由守卫按写死的 role→码判断，改完矩阵页面上不动。
   第 5 条用例先把后端下发给前端的 ``permissions`` 钉住，前端改造由下一批做。

库隔离口径与 tests/test_mandatory_items.py 一致（``ai_cloud_test`` + itest 前缀），
本模块跑前跑后都把矩阵复位成代码默认值：留一行脏授权会让后面的模块 403/403 错得莫名其妙。
"""

from __future__ import annotations

from typing import Any

import pytest
from app.main import create_app
from app.models.role_permission import RolePermission
from app.schemas.user import ROLES
from app.services.rbac import (
    DEFAULT_PERMISSION_ROLES,
    PERMISSION_LABELS,
    PROTECTED_ADMIN_CODES,
    _module_of,
)
from fastapi.testclient import TestClient
from sqlalchemy import delete, insert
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
PW = "ITest#Rbac-2026"


def _seed_default_matrix(engine: Engine) -> None:
    """把测试库的授权行清成"代码默认矩阵"，与迁移播种的结果一致。"""
    with engine.begin() as conn:
        conn.execute(delete(RolePermission))
        conn.execute(
            insert(RolePermission).values(
                [
                    {"role": role, "code": perm_code}
                    for perm_code, roles in DEFAULT_PERMISSION_ROLES.items()
                    for role in roles
                ]
            )
        )


@pytest.fixture(scope="module", autouse=True)
def _matrix_restored(schema: Engine) -> Any:
    _seed_default_matrix(schema)
    yield
    _seed_default_matrix(schema)


def _new_user(client: TestClient, admin: dict[str, str], role: str) -> dict[str, str]:
    """建一个该角色的账号并返回它的请求头（走真接口，顺带证明建号路径本身通）。"""
    username = code(role)
    payload_of(
        client.post(
            f"{_PREFIX}/users",
            json={"username": username, "password": PW, "real_name": "矩阵用例账号", "role": role},
            headers=admin,
        )
    )
    return login(client, username, PW)


def _codes_of_role(client: TestClient, headers: dict[str, str]) -> list[str]:
    """该账号当前实际生效的码——读 /auth/me，后端矩阵就是它的数据源。"""
    return payload_of(client.get(f"{_PREFIX}/auth/me", headers=headers))["permissions"]


def _envelope(response: Any) -> tuple[int, int, str]:
    body = response.json()
    return response.status_code, body["code"], body["message"]


def _default_codes(role: str) -> list[str]:
    """代码默认矩阵里该角色的码——库为空时读侧就回这一份。"""
    return sorted(c for c, roles in DEFAULT_PERMISSION_ROLES.items() if role in roles)


# ------------------------------ 路由与可见性 ------------------------------
def test_matrix_routes_registered() -> None:
    """读接口与写接口都在册，路径与前端要对接的那两条逐字一致。"""
    paths = create_app().openapi()["paths"]
    assert "get" in paths["/api/v1/roles/permissions"]
    assert "put" in paths["/api/v1/roles/{role}/permissions"]


def test_matrix_is_admin_only(client: TestClient, admin: dict[str, str]) -> None:
    """矩阵读写都只给平台管理员：调度员与客户连读都不该读到。"""
    body = payload_of(client.get(f"{_PREFIX}/roles/permissions", headers=admin))
    assert {item["code"] for item in body["permissions"]} == set(DEFAULT_PERMISSION_ROLES)
    assert [role["role"] for role in body["roles"]] == list(ROLES)
    assert body["seeded"] is True
    assert "system:user:manage" in body["protected_codes"]

    for role in ("scheduler", "customer", "operator"):
        headers = _new_user(client, admin, role)
        status, biz_code, _ = _envelope(client.get(f"{_PREFIX}/roles/permissions", headers=headers))
        assert (status, biz_code) == (403, 10003), role
        status, biz_code, _ = _envelope(
            client.put(
                f"{_PREFIX}/roles/customer/permissions",
                json={"codes": ["chat:use"]},
                headers=headers,
            )
        )
        assert (status, biz_code) == (403, 10003), role


# ------------------------------ 改了就生效 ------------------------------
def test_granting_a_code_takes_effect_immediately(
    client: TestClient, admin: dict[str, str]
) -> None:
    """客户本来调不了 /devices（403），把 device:view 加进客户角色后立刻能调。

    这里不能重启进程、也不能换新 token：同一个人、同一张 token，改的只是矩阵。
    """
    headers = _new_user(client, admin, "customer")
    assert client.get(f"{_PREFIX}/devices", headers=headers).status_code == 403

    before = _codes_of_role(client, headers)
    assert "device:view" not in before
    saved = payload_of(
        client.put(
            f"{_PREFIX}/roles/customer/permissions",
            json={"codes": [*before, "device:view"]},
            headers=admin,
        )
    )
    assert "device:view" in saved["codes"]

    assert client.get(f"{_PREFIX}/devices", headers=headers).status_code == 200
    assert "device:view" in _codes_of_role(client, headers)


def test_revoking_a_code_takes_effect_immediately(
    client: TestClient, admin: dict[str, str]
) -> None:
    """反向同样要立即生效：调度员有 pool:view，摘掉之后 /pools 应当 403。

    只测授权会掩盖一个不对称的错误实现——比如兜底逻辑写成"查不到就按默认放行"，
    那样撤销永远不生效，而授权看起来是正常的。
    """
    headers = _new_user(client, admin, "scheduler")
    assert client.get(f"{_PREFIX}/pools", headers=headers).status_code == 200

    kept = [c for c in _codes_of_role(client, headers) if c != "pool:view"]
    payload_of(
        client.put(f"{_PREFIX}/roles/scheduler/permissions", json={"codes": kept}, headers=admin)
    )

    status, biz_code, _ = _envelope(client.get(f"{_PREFIX}/pools", headers=headers))
    assert (status, biz_code) == (403, 10003)
    # 其余能力不受牵连：dashboard:view 还在，说明替换只动了这一个角色
    assert client.get(f"{_PREFIX}/dashboard/overview", headers=headers).status_code == 200


def test_me_lists_the_matrix_not_a_hardcoded_mirror(
    client: TestClient, admin: dict[str, str]
) -> None:
    """``/auth/me`` 的 permissions 必须与矩阵同源，前端才能删掉那份手写镜像。"""
    headers = _new_user(client, admin, "operator")
    assert _codes_of_role(client, headers) == _default_codes("operator")

    payload_of(
        client.put(
            f"{_PREFIX}/roles/operator/permissions",
            json={"codes": ["billing:view", "dashboard:view"]},
            headers=admin,
        )
    )
    assert _codes_of_role(client, headers) == ["billing:view", "dashboard:view"]


# ------------------------------ 护栏 ------------------------------
def test_admin_cannot_remove_its_own_door_key(client: TestClient, admin: dict[str, str]) -> None:
    """摘掉 system:user:manage 要被拒，而且拒了之后管理员还能改矩阵。

    这条护栏的意义不在"改错了"，而在"改完就再也改不回来了"：那个码既是用户管理入口，
    也是这两个接口自己的守门码。
    """
    codes = sorted(c for c, roles in DEFAULT_PERMISSION_ROLES.items() if "admin" in roles)
    without_key = [c for c in codes if c != "system:user:manage"]

    status, biz_code, message = _envelope(
        client.put(f"{_PREFIX}/roles/admin/permissions", json={"codes": without_key}, headers=admin)
    )
    assert (status, biz_code) == (422, 10002)
    assert "system:user:manage" in message

    # 被拒不是一句提示就完了：矩阵必须一个字都没变，管理员的门还在
    body = payload_of(client.get(f"{_PREFIX}/roles/permissions", headers=admin))
    assert body["roles"][0]["codes"] == codes


def test_unknown_code_is_rejected_and_nothing_is_written(
    client: TestClient, admin: dict[str, str]
) -> None:
    """码表由代码维护：写一个没登记的码要报清楚是哪个码，且那次替换整体不生效。"""
    before = _codes_of_role(client, admin)
    status, biz_code, message = _envelope(
        client.put(
            f"{_PREFIX}/roles/admin/permissions",
            json={"codes": [*before, "device:peek"]},
            headers=admin,
        )
    )
    assert (status, biz_code) == (422, 10002)
    assert "device:peek" in message
    assert _codes_of_role(client, admin) == before


def test_unknown_role_is_not_found(client: TestClient, admin: dict[str, str]) -> None:
    """角色只有四种：凭空写一个角色等于造出一个没有账号使用的权限域。"""
    status, biz_code, _ = _envelope(
        client.put(
            f"{_PREFIX}/roles/auditor/permissions",
            json={"codes": ["chat:use"]},
            headers=admin,
        )
    )
    assert (status, biz_code) == (404, 10004)


def test_empty_table_falls_back_to_code_defaults(
    client: TestClient, admin: dict[str, str], schema: Engine
) -> None:
    """迁移没跑到的环境不该整个平台 403：空表按代码默认矩阵鉴权，并如实标出 seeded=False。"""
    with schema.begin() as conn:
        conn.execute(delete(RolePermission))

    body = payload_of(client.get(f"{_PREFIX}/roles/permissions", headers=admin))
    assert body["seeded"] is False
    assert body["roles"][0]["codes"] == _default_codes("admin")
    assert client.get(f"{_PREFIX}/dashboard/overview", headers=admin).status_code == 200

    # 从空表直接改一个角色也必须先铺满默认值，否则另外三个角色会跟着一起 403
    payload_of(
        client.put(
            f"{_PREFIX}/roles/customer/permissions",
            json={"codes": ["chat:use", "dashboard:view"]},
            headers=admin,
        )
    )
    headers = _new_user(client, admin, "scheduler")
    assert client.get(f"{_PREFIX}/dashboard/overview", headers=headers).status_code == 200
    body = payload_of(client.get(f"{_PREFIX}/roles/permissions", headers=admin))
    assert body["seeded"] is True
    assert [role["codes"] for role in body["roles"] if role["role"] == "scheduler"] == [
        _default_codes("scheduler")
    ]
    _seed_default_matrix(schema)


# ------------------------------ 码表自洽 ------------------------------
def test_every_code_has_a_label_and_a_module() -> None:
    """码、中文名、模块分组三者必须一一对应，缺一个矩阵页就会渲染出空格子。"""
    assert set(PERMISSION_LABELS) == set(DEFAULT_PERMISSION_ROLES)
    assert all(PERMISSION_LABELS[code].strip() for code in PERMISSION_LABELS)
    assert all(_module_of(code) != "其他" for code in DEFAULT_PERMISSION_ROLES)


def test_protected_codes_are_granted_to_admin_by_default() -> None:
    """护栏的前提：默认矩阵确实把这些码给了 admin，否则"不许摘"就成了"永远没有"。"""
    assert set(_default_codes("admin")) >= PROTECTED_ADMIN_CODES


def test_default_matrix_roles_are_the_four_product_roles() -> None:
    """角色只能取 t_user.role 的那四种：脏角色字符串会造出一个没人能用、也没人能改的权限域。"""
    from app.schemas.user import ROLES

    granted = {role for roles in DEFAULT_PERMISSION_ROLES.values() for role in roles}
    assert granted <= set(ROLES), granted - set(ROLES)
