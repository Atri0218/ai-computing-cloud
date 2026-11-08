"""项目三 Agent 核心行为测试。"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from app.agents.catalog import AGENTS
from app.agents.contracts import (
    RunBudget,
    RunContext,
    ToolObservation,
)
from app.agents.dify_client import DifyClient
from app.agents.react_engine import ReActEngine
from app.agents.report_agent import ReportAgent
from app.agents.router_agent import RouterAgent
from app.agents.tool_gateway import ToolGateway
from app.agents.tool_specs import TOOL_ALLOWLISTS
from app.services.kb_llm import LlmToolCall, LlmToolReply
from app.services.secret_box import decrypt_api_key, encrypt_api_key


class MemorySink:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def emit(self, **event: object) -> None:
        self.events.append(event)


class FakeKb:
    def __init__(self, *, with_hit: bool = True) -> None:
        self.with_hit = with_hit
        self.queries: list[str] = []

    async def retrieve(self, query: str, top_k: int, document_id: int | None):
        self.queries.append(query)
        if not self.with_hit:
            return [], {}
        hit = SimpleNamespace(
            chunk_id="chunk-1",
            document_id=1,
            chunk_index=0,
            text="排队中的任务可以取消，预付金额按未使用时长退回。",
            similarity=0.92,
            page_no=3,
            section_title="任务取消",
        )
        return [hit], {1: "05_任务调度与作业生命周期.md"}


class FakeMcp:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def call(self, name: str, arguments: dict[str, object]):
        self.calls.append((name, arguments))
        assert name == "get_job_status"
        return {
            "job_no": arguments["job_no"],
            "status": "queued",
            "job_type": "training",
            "gpu_num": 2,
            "customer_id": 7,
        }


class ScriptedToolModel:
    def __init__(self) -> None:
        self.round = 0
        self.saw_queued_result = False

    async def chat_with_tools(self, messages, tools):
        self.round += 1
        if self.round == 1:
            return LlmToolReply(
                content="",
                tool_calls=[
                    LlmToolCall(
                        id="call-1",
                        name="get_job_status",
                        arguments={"job_no": "JOB20261108000001"},
                    )
                ],
            )
        if self.round == 2:
            self.saw_queued_result = any(
                message.get("role") == "tool" and "queued" in str(message.get("content"))
                for message in messages
            )
            return LlmToolReply(
                content="",
                tool_calls=[
                    LlmToolCall(
                        id="call-2",
                        name="search_knowledge",
                        arguments={"query": "排队中的任务取消与预付退款规则"},
                    )
                ],
            )
        return LlmToolReply(
            content="任务仍在排队，可以取消；预付金额按规则退回 [1]。",
            tool_calls=[],
        )


class MissingArgModel:
    def __init__(self) -> None:
        self.round = 0

    async def chat_with_tools(self, messages, tools):
        self.round += 1
        if self.round == 1:
            return LlmToolReply(
                content="",
                tool_calls=[LlmToolCall(id="bad", name="get_job_status", arguments={})],
            )
        assert any("参数校验失败" in str(item.get("content")) for item in messages)
        return LlmToolReply(
            content="请提供任务编号，我才能查询真实状态。",
            tool_calls=[],
        )


class EndlessToolModel:
    async def chat_with_tools(self, messages, tools):
        return LlmToolReply(
            content="",
            tool_calls=[
                LlmToolCall(
                    id="repeat",
                    name="search_knowledge",
                    arguments={"query": "任务规则"},
                )
            ],
        )


def context() -> RunContext:
    return RunContext(
        user_id=7,
        role="customer",
        access_token="secret-token",
        trace_id="trace-test",
        top_k=5,
    )


@pytest.mark.asyncio
async def test_react_uses_previous_tool_result_for_next_query() -> None:
    budget = RunBudget(max_tool_calls=5, max_replans=1)
    sink = MemorySink()
    mcp = FakeMcp()
    kb = FakeKb()
    gateway = ToolGateway(
        kb=kb,
        context=context(),
        budget=budget,
        sink=sink,
        scope="service",
        mcp_client=mcp,
    )
    model = ScriptedToolModel()
    engine = ReActEngine(model=model, gateway=gateway, budget=budget)

    result = await engine.run(system_prompt="system", question="任务能取消吗？")

    assert result.status == "succeeded"
    assert model.saw_queued_result is True
    assert budget.tool_calls == 2
    assert mcp.calls[0][1]["job_no"] == "JOB20261108000001"
    assert "排队" in kb.queries[0]
    assert result.citations[0]["document_name"] == "05_任务调度与作业生命周期.md"
    assert not any("secret-token" in str(item) for item in sink.events)


@pytest.mark.asyncio
async def test_missing_required_argument_is_recorded_and_agent_asks() -> None:
    budget = RunBudget(max_tool_calls=5, max_replans=1)
    sink = MemorySink()
    gateway = ToolGateway(
        kb=FakeKb(),
        context=context(),
        budget=budget,
        sink=sink,
        scope="service",
        mcp_client=FakeMcp(),
    )
    engine = ReActEngine(model=MissingArgModel(), gateway=gateway, budget=budget)

    result = await engine.run(system_prompt="system", question="我的任务能取消吗？")

    assert budget.tool_calls == 1
    assert result.status == "succeeded"
    assert "系统当前不可用" in result.answer
    assert "请提供任务编号" in result.answer
    assert any(event.get("error_code") == "invalid_tool_arguments" for event in sink.events)


@pytest.mark.asyncio
async def test_tool_budget_stops_at_five_calls() -> None:
    budget = RunBudget(max_tool_calls=5, max_replans=1)
    gateway = ToolGateway(
        kb=FakeKb(with_hit=False),
        context=context(),
        budget=budget,
        sink=MemorySink(),
        scope="service",
        mcp_client=FakeMcp(),
    )
    engine = ReActEngine(model=EndlessToolModel(), gateway=gateway, budget=budget)

    result = await engine.run(system_prompt="system", question="一直查")

    assert result.status == "stopped"
    assert result.stop_reason == "tool_budget_exceeded"
    assert budget.tool_calls == 5


class FakeReportGateway:
    allowlist = frozenset(
        {
            "get_billing_summary",
            "get_job_type_breakdown",
            "get_alert_summary",
            "search_knowledge",
            "run_dify_report_workflow",
        }
    )

    def __init__(self, budget: RunBudget) -> None:
        self.calls: list[str] = []
        self.budget = budget

    async def execute(self, name: str, arguments: dict[str, object]) -> ToolObservation:
        self.budget.consume_tool()
        self.calls.append(name)
        data = {
            "get_billing_summary": {
                "month": arguments.get("month"),
                "total_amount": 128000,
                "order_count": 32,
            },
            "get_job_type_breakdown": {
                "month": arguments.get("month"),
                "total": 20,
                "items": [{"job_type": "training", "count": 20, "ratio": 1.0}],
            },
            "get_alert_summary": {
                "month": arguments.get("month"),
                "total": 3,
                "open_count": 1,
            },
            "search_knowledge": {"context": "月报按订单创建日期统计 [1]"},
            "run_dify_report_workflow": {"report": "Dify 已生成报告"},
        }[name]
        citations = (
            [{"ref_no": 1, "chunk_id": "c1", "document_id": 6, "document_name": "06_计费.md"}]
            if name == "search_knowledge"
            else []
        )
        return ToolObservation(tool_name=name, data=data, citations=citations)


class ScriptedReportModel:
    def __init__(self) -> None:
        self.json_round = 0

    async def chat_json(self, messages):
        self.json_round += 1
        if self.json_round == 1:
            return {
                "plan": [
                    {
                        "tool": "get_billing_summary",
                        "arguments": {"month": "2026-10"},
                        "purpose": "收入",
                    }
                ]
            }
        return {
            "plan": [
                {
                    "tool": "get_job_type_breakdown",
                    "arguments": {"month": "2026-10"},
                    "purpose": "补查任务结构",
                },
                {
                    "tool": "get_alert_summary",
                    "arguments": {"month": "2026-10"},
                    "purpose": "补查告警",
                },
                {
                    "tool": "search_knowledge",
                    "arguments": {"query": "月度运营报告统计口径"},
                    "purpose": "补查口径",
                },
                {
                    "tool": "run_dify_report_workflow",
                    "arguments": {"focus": "运营概况"},
                    "purpose": "生成叙述",
                },
            ]
        }

    async def chat(self, messages):
        return "## 上月运营报告\n\n收入 128000 元，任务结构已补齐，告警 3 条。"


@pytest.mark.asyncio
async def test_langgraph_report_replans_missing_data() -> None:
    budget = RunBudget(max_tool_calls=5, max_replans=1)
    gateway = FakeReportGateway(budget)
    agent = ReportAgent(
        llm=ScriptedReportModel(),
        kb=FakeKb(),
        context=RunContext(
            user_id=1,
            role="admin",
            access_token="secret",
            trace_id="trace-report",
        ),
        budget=budget,
        sink=MemorySink(),
        gateway=gateway,
    )

    result = await agent.run("帮我出一份 2026-10 的月度报告")

    assert result.status == "succeeded"
    assert budget.replans == 1
    assert gateway.calls == [
        "get_billing_summary",
        "get_job_type_breakdown",
        "get_alert_summary",
        "search_knowledge",
        "run_dify_report_workflow",
    ]
    assert budget.tool_calls == 5
    assert "上月运营报告" in result.answer


class LowConfidenceRouterModel:
    async def chat_json(self, messages):
        return {"skill": "billing", "confidence": 0.2, "task": "不确定"}


@pytest.mark.asyncio
async def test_router_asks_when_confidence_is_low() -> None:
    agent = RouterAgent(
        llm=LowConfidenceRouterModel(),
        kb=FakeKb(),
        context=context(),
        budget=RunBudget(max_tool_calls=5, max_replans=1),
        sink=MemorySink(),
    )

    result = await agent.run("帮我处理一下")

    assert result.status == "succeeded"
    assert result.route_skill == "billing"
    assert result.stop_reason == "clarification_required"
    assert "作业任务" in result.answer


def test_model_api_key_is_encrypted_at_rest() -> None:
    cipher = encrypt_api_key("sk-test-secret-value")

    assert "sk-test-secret-value" not in cipher
    assert decrypt_api_key(cipher) == "sk-test-secret-value"


def test_service_agent_is_compute_diagnostics_not_ecommerce_support() -> None:
    agent = AGENTS["service"]

    assert agent.name == "算力作业诊断助手"
    assert "get_pool_status" in TOOL_ALLOWLISTS["service"]
    assert "get_job_billing" not in TOOL_ALLOWLISTS["service"]
    assert all("退款" not in question for question in agent.sample_questions)


@pytest.mark.asyncio
async def test_dify_client_serializes_facts_for_start_variable() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        captured["path"] = request.url.path
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "data": {
                    "status": "succeeded",
                    "outputs": {"report": "Dify 报告"},
                }
            },
        )

    client = DifyClient(
        base_url="http://dify.test",
        api_key="app-test",
        workflow_key="",
        transport=httpx.MockTransport(handler),
    )
    result = await client.run_monthly_report(
        facts={"revenue": 100},
        focus="运营情况",
    )

    assert captured["path"] == "/v1/workflows/run"
    inputs = captured["inputs"]
    assert isinstance(inputs["facts_json"], str)
    assert '"revenue": 100' in inputs["facts_json"]
    assert result["report"] == "Dify 报告"
