"""绿色算力优化 Skill 的查询和 Markdown 交付测试。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.agents.tool_gateway import ToolGateway
from app.services.agent_actions import AgentActionService
from app.services.agent_tools import AgentToolService


class FakeEnergyMetrics:
    def __init__(self, rows: list[SimpleNamespace]) -> None:
        self.rows = rows

    async def list_by_range(self, start: date, end: date) -> list[SimpleNamespace]:
        return self.rows


@pytest.mark.asyncio
async def test_energy_summary_returns_real_trend_and_scope_limitation() -> None:
    metrics = [
        SimpleNamespace(
            record_date=date(2026, 11, 10),
            pue=Decimal("1.31"),
            total_energy=Decimal("1200"),
            carbon_emission=Decimal("600"),
        ),
        SimpleNamespace(
            record_date=date(2026, 11, 11),
            pue=Decimal("1.29"),
            total_energy=Decimal("1100"),
            carbon_emission=Decimal("550"),
        ),
    ]
    service = AgentToolService(
        SimpleNamespace(energy_metrics=FakeEnergyMetrics(metrics)),
    )

    result = await service.energy_summary(
        SimpleNamespace(role="admin"),
        days=2,
    )

    assert result["available"] is True
    assert result["latest_pue"] == 1.29
    assert result["total_energy_kwh"] == 2300.0
    assert result["scope"] == "data_center"
    assert "不能把单池利用率" in result["limitation"]


def test_optimization_markdown_contains_metrics_advice_and_boundary() -> None:
    gateway = object.__new__(ToolGateway)
    gateway._business_observations = {
        "get_pool_status": {
            "pools": [
                {
                    "pool_code": "POOL-A",
                    "pool_name": "训练池",
                    "total_gpu": 32,
                    "used_gpu": 8,
                    "available_gpu": 24,
                }
            ]
        },
        "get_energy_summary": {
            "days": 30,
            "latest_pue": 1.31,
            "average_pue": 1.28,
            "total_energy_kwh": 30000,
            "carbon_emission_kg": 15000,
            "limitation": "全数据中心口径",
        },
    }
    gateway._last_dify_report = "Dify 分析摘要"

    content = gateway._build_optimization_markdown(
        {
            "title": "绿色算力优化建议书",
            "summary": "训练池利用率偏低，建议提高调度比例",
            "reason": "真实利用率 25%",
            "recommendations": ["将新训练任务优先调度到 POOL-A"],
        }
    )

    assert content.startswith("# 绿色算力优化建议书")
    assert "POOL-A" in content
    assert "25.00%" in content
    assert "Dify 分析摘要" in content
    assert "没有自动迁移任务" in content and "修改任何资源池配置" in content


def test_dify_monthly_report_is_sanitized_for_green_optimization() -> None:
    report = """# 智算云月度运营报告
## 2. 分项说明
### 2.1 收入情况
- 收入数据缺失
### 2.2 任务类型结构与资源利用率
- GPU 利用率偏低
"""

    cleaned = ToolGateway._sanitize_dify_report(report)

    assert "月度运营报告" not in cleaned
    assert "收入情况" not in cleaned
    assert "收入数据缺失" not in cleaned
    assert "资源利用率观察" in cleaned
    assert "GPU 利用率偏低" in cleaned


@pytest.mark.asyncio
async def test_markdown_download_is_owned_and_limited_to_document_actions() -> None:
    action = SimpleNamespace(
        id=9,
        action_no="ACT20261113TEST",
        requested_by=7,
        action_type="resource_optimization",
        payload={"content": "# 绿色算力优化建议书\n\n真实建议"},
    )

    class FakeActionRepository:
        async def get_owned(self, action_id: int, user_id: int):
            return action if action_id == 9 and user_id == 7 else None

    service = AgentActionService(SimpleNamespace(agent_actions=FakeActionRepository()))
    filename, content = await service.get_markdown_document(
        9,
        user=SimpleNamespace(id=7),
    )

    assert filename == "ACT20261113TEST.md"
    assert content.startswith("# 绿色算力优化建议书")
