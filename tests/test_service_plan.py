"""服务套餐（价目表）的可编辑规则：接口在册、入参收得住、默认价目可用。

套餐从 ``SERVICE_PLANS`` 常量改成 ``t_service_plan`` 表之后，"能不能改价"变成了
两件可测的事：路由必须存在（否则前端点了拿 404），入参必须收得住（否则
¥0 的套餐会一路写进价目表并对客户展示成免费）。
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError


def test_plan_write_routes_registered(client: TestClient) -> None:
    """/billing/plans 的三个写操作都要在册，且都挂在计费中心路由下。"""
    paths = client.get("/openapi.json").json()["paths"]
    plan_path = "/api/v1/billing/plans"
    detail_path = "/api/v1/billing/plans/{plan_id}"
    assert "get" in paths.get(plan_path, {})
    assert "post" in paths.get(plan_path, {})
    assert {"patch", "delete"} <= set(paths.get(detail_path, {}))


def test_unit_price_must_be_positive() -> None:
    """0 元套餐不能提交：校验放行后价目表会直接对客户显示"¥ 0.0000"。"""
    from app.schemas.billing import ServicePlanCreate

    payload = {
        "code": "gpu-trial",
        "name": "GPU 试用套餐",
        "billing_type": "hourly",
        "description": "新用户首单试用",
    }
    with pytest.raises(ValidationError):
        ServicePlanCreate(**payload, unit_price="0")
    with pytest.raises(ValidationError):
        ServicePlanCreate(**payload, unit_price="-1")
    assert ServicePlanCreate(**payload, unit_price="0.0001").unit_price > 0


def test_billing_type_must_match_order_enum() -> None:
    """套餐的计费方式与订单同一套取值：不一致的话单价口径无处解释，建单也对不上。"""
    from app.schemas.billing import ServicePlanCreate

    with pytest.raises(ValidationError):
        ServicePlanCreate(
            code="gpu-weekly",
            name="GPU 包周",
            billing_type="weekly",
            unit_price="100",
            description="按周计费",
        )


def test_plan_update_does_not_accept_code() -> None:
    """编码是价目的自然键，PATCH 不开放改码，否则前端 :key 与外部引用一起失效。"""
    from app.schemas.billing import ServicePlanUpdate

    assert "code" not in ServicePlanUpdate.model_fields
    assert ServicePlanUpdate(unit_price="30").model_dump(exclude_unset=True) == {
        "unit_price": Decimal("30")
    }


def test_default_plans_cover_every_billing_type_and_unique_codes() -> None:
    """播种用的默认价目必须自洽：编码重复会让第二次 create_plan 撞 10009，
    少一种计费方式则 /billing/orders 的筛选与账单口径缺一块。"""
    from app.schemas.billing import BILLING_TYPES
    from app.services.billing import DEFAULT_SERVICE_PLANS

    codes = [plan.code for plan in DEFAULT_SERVICE_PLANS]
    assert len(codes) == len(set(codes))
    assert {plan.billing_type for plan in DEFAULT_SERVICE_PLANS} == set(BILLING_TYPES)
    assert all(plan.unit_price > 0 for plan in DEFAULT_SERVICE_PLANS)
