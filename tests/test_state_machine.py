"""状态机单元测试（不碰数据库，理由见 tests/conftest.py）。

覆盖两个"业务规则约束"的得分点：
- 订单：待支付 → 已支付 → 已结算，单向、不可跳级、结算后整行锁定；
- 告警：open → resolved 闭环，禁止回退与重复处理。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from app.exceptions import ConflictError
from app.schemas.alert import ALERT_STATUSES
from app.schemas.billing import ORDER_STATUSES, ORDER_TRANSITIONS
from app.services.alert import ensure_alert_closable
from app.services.billing import ensure_order_transition

WEB_ORDER_VIEW = Path(__file__).resolve().parents[1] / "frontend/src/views/billing/OrderView.vue"


def test_order_transition_table_covers_every_status() -> None:
    """每个订单状态都必须有出边定义（终态也要显式写成空元组）。

    漏一个键就会在将来加状态时静默落到 ``ORDER_TRANSITIONS.get(current, ())``
    的空默认值上，把正常流转一起拒成 409。
    """
    assert set(ORDER_TRANSITIONS) == set(ORDER_STATUSES)
    for targets in ORDER_TRANSITIONS.values():
        assert set(targets) <= set(ORDER_STATUSES)


def test_order_machine_is_forward_only() -> None:
    assert ensure_order_transition("unpaid", "paid") is None
    assert ensure_order_transition("paid", "settled") is None


def test_order_same_status_is_no_op() -> None:
    """重复提交当前状态不报错：前端可能连带其他字段一起 PATCH。"""
    assert ensure_order_transition("paid", "paid") is None


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("paid", "unpaid"),
        ("settled", "paid"),
        ("settled", "unpaid"),
        ("unpaid", "settled"),
    ],
)
def test_order_backward_and_skip_rejected(current: str, target: str) -> None:
    """回退和跳级都要 409：改前 update_order 直接 setattr，任何方向都能写库。"""
    with pytest.raises(ConflictError) as exc:
        ensure_order_transition(current, target)
    assert exc.value.http_status == 409
    assert current in exc.value.message and target in exc.value.message


def test_settled_order_has_no_way_out() -> None:
    assert ORDER_TRANSITIONS["settled"] == ()


def test_alert_can_only_be_closed_once() -> None:
    assert ensure_alert_closable("open", "resolved") is None
    for current in ("resolved",):
        for target in ALERT_STATUSES:
            with pytest.raises(ConflictError):
                ensure_alert_closable(current, target)


def test_alert_cannot_go_backwards() -> None:
    """已闭环的告警退回 open 会抹掉 handler_id 留痕，并让未闭环统计失真。"""
    with pytest.raises(ConflictError):
        ensure_alert_closable("resolved", "open")


def test_alert_reopen_target_rejected() -> None:
    with pytest.raises(ConflictError):
        ensure_alert_closable("open", "open")


def test_frontend_order_buttons_match_backend_machine() -> None:
    """前端按钮推进的目标必须落在后端状态机的出边里，否则点了就 409。

    口径一致性是这个项目反复踩过的坑（前端硬编码过 device_type=cpu、
    status=online 这类后端不认的取值），所以把它写成测试而不是靠人对文档。
    """
    source = WEB_ORDER_VIEW.read_text("utf-8")
    match = re.search(r"const NEXT_STATUS = \{([^}]*)\}", source)
    assert match, "OrderView.vue 的 NEXT_STATUS 定义方式变了，请同步更新本测试"
    frontend = dict(
        (key.strip().strip("'\""), value.strip().strip("'\""))
        for key, value in re.findall(r"(\w+)\s*:\s*'([^']+)'", match.group(1))
    )
    backend = {src: targets[0] for src, targets in ORDER_TRANSITIONS.items() if targets}
    assert frontend == backend
