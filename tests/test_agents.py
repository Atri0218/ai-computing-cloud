"""项目三 Agent 核心行为测试。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from app.agents.alert_agent import AlertClosureAgent
from app.agents.catalog import AGENTS
from app.agents.contracts import RunBudget, RunContext, ToolObservation
from app.agents.dify_client import DifyClient
from app.agents.react_engine import ReActEngine
from app.agents.router_agent import RouterAgent
from app.agents.tool_gateway import ToolGateway
from app.agents.tool_specs import TOOL_ALLOWLISTS
from app.api.v1.endpoints.agents import _stream_agent_events
from app.exceptions import AppError
from app.main import create_app
from app.schemas.agent import AgentRunIn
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
            text="排队任务调整优先级须由调度员确认；任务规则以真实状态为准。",
            similarity=0.92,
            page_no=3,
            section_title="任务处置",
        )
        return [hit], {1: "05_任务调度与作业生命周期.md"}


class FakeMcp:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def call(
        self,
        name: str,
        arguments: dict[str, object],
        *,
        extra_headers: dict[str, str] | None = None,
    ):
        self.calls.append((name, arguments))
        if name == "get_job_status":
            return {
                "job_no": arguments["job_no"],
                "status": "queued",
                "job_type": "training",
                "gpu_num": 2,
                "customer_id": 7,
                "pool_id": 2,
                "queue_hold": True,
            }
        if name == "get_pool_status":
            return {
                "pools": [
                    {
                        "pool_id": 2,
                        "pool_code": "GPU-A",
                        "available_gpu": 0,
                        "used_gpu": 8,
                        "total_gpu": 8,
                    }
                ]
            }
        if name == "create_action_proposal":
            assert extra_headers == {
                "X-Agent-Scope": "job",
                "X-Trace-ID": "trace-test",
            }
            return {
                "id": 9,
                "action_no": "ACT20261108TEST0001",
                "action_type": "job_priority",
                "status": "pending_confirmation",
                "summary": "把排队任务调整为高优先级",
                "target_ref": arguments["target_ref"],
            }
        raise AssertionError(name)


class ScriptedToolModel:
    def __init__(self) -> None:
        self.round = 0
        self.saw_pool_result = False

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
            self.saw_pool_result = any(
                message.get("role") == "tool" and "available_gpu" in str(message.get("content"))
                for message in messages
            )
            return LlmToolReply(
                content="",
                tool_calls=[
                    LlmToolCall(
                        id="call-2",
                        name="get_pool_status",
                        arguments={"pool_id": 2},
                    )
                ],
            )
        if self.round == 3:
            self.saw_pool_result = any(
                message.get("role") == "tool" and "available_gpu" in str(message.get("content"))
                for message in messages
            )
            return LlmToolReply(
                content="",
                tool_calls=[
                    LlmToolCall(
                        id="call-3",
                        name="search_knowledge",
                        arguments={"query": "排队任务调整调度优先级规则"},
                    )
                ],
            )
        if self.round == 4:
            return LlmToolReply(
                content="",
                tool_calls=[
                    LlmToolCall(
                        id="call-4",
                        name="create_action_proposal",
                        arguments={
                            "action_type": "job_priority",
                            "target_ref": "JOB20261108000001",
                            "summary": "把排队任务调整为高优先级",
                            "reason": "资源池无余量，用户要求优先调度 [1]",
                            "payload": {"priority": 3},
                        },
                    )
                ],
            )
        return LlmToolReply(
            content="已创建处置单 ACT20261108TEST0001，等待确认后调整优先级 [1]。",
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


class FinalBeforeActionModel:
    """模拟模型查到 queue_hold 后只想给建议、漏掉动作提议的情况。"""

    def __init__(self) -> None:
        self.round = 0
        self.saw_nudge = False

    async def chat_with_tools(self, messages, tools):
        self.round += 1
        if self.round == 1:
            return LlmToolReply(
                content="",
                tool_calls=[
                    LlmToolCall(
                        id="job",
                        name="get_job_status",
                        arguments={"job_no": "JOB20261028134F4F"},
                    )
                ],
            )
        if self.round == 2:
            return LlmToolReply(content="任务已暂停调度，可以恢复。", tool_calls=[])
        self.saw_nudge = any(
            message.get("role") == "system" and "不能只给建议后结束" in str(message.get("content"))
            for message in messages
        )
        return LlmToolReply(
            content="",
            tool_calls=[
                LlmToolCall(
                    id="proposal",
                    name="create_action_proposal",
                    arguments={
                        "action_type": "job_resume",
                        "target_ref": "JOB20261028134F4F",
                        "summary": "恢复暂停任务",
                        "reason": "真实任务 queue_hold=true",
                        "payload": {},
                    },
                )
            ],
        )

    async def final(self):
        return LlmToolReply(
            content="已创建恢复调度处置单 ACT20261108TEST0001，等待管理员确认。",
            tool_calls=[],
        )


def context(role: str = "admin") -> RunContext:
    return RunContext(
        user_id=7,
        role=role,
        access_token="secret-token",
        trace_id="trace-test",
        top_k=5,
    )


@pytest.mark.asyncio
async def test_react_uses_previous_results_and_proposes_real_action() -> None:
    budget = RunBudget(max_tool_calls=5, max_replans=1)
    sink = MemorySink()
    mcp = FakeMcp()
    gateway = ToolGateway(
        kb=FakeKb(),
        context=context(),
        budget=budget,
        sink=sink,
        scope="job",
        mcp_client=mcp,
    )
    model = ScriptedToolModel()
    engine = ReActEngine(model=model, gateway=gateway, budget=budget)

    result = await engine.run(system_prompt="system", question="任务排队，帮我调整优先级")

    assert result.status == "succeeded"
    assert model.saw_pool_result is True
    assert budget.tool_calls == 4
    assert [name for name, _ in mcp.calls] == [
        "get_job_status",
        "get_pool_status",
        "create_action_proposal",
    ]
    assert mcp.calls[-1][1]["target_ref"] == "JOB20261108000001"
    assert "ACT20261108TEST0001" in result.answer
    assert not any("secret-token" in str(item) for item in sink.events)


@pytest.mark.asyncio
async def test_missing_required_argument_is_recorded_and_agent_asks() -> None:
    budget = RunBudget(max_tool_calls=5, max_replans=1)
    sink = MemorySink()
    gateway = ToolGateway(
        kb=FakeKb(),
        context=context("customer"),
        budget=budget,
        sink=sink,
        scope="job",
        mcp_client=FakeMcp(),
    )
    engine = ReActEngine(model=MissingArgModel(), gateway=gateway, budget=budget)

    result = await engine.run(system_prompt="system", question="我的任务能取消吗？")

    assert budget.tool_calls == 1
    assert result.status == "succeeded"
    assert "工具没有取得有效业务结果" in result.answer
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
        scope="job",
        mcp_client=FakeMcp(),
    )
    engine = ReActEngine(model=EndlessToolModel(), gateway=gateway, budget=budget)

    result = await engine.run(system_prompt="system", question="一直查")

    assert result.status == "stopped"
    assert result.stop_reason == "tool_budget_exceeded"
    assert budget.tool_calls == 5


@pytest.mark.asyncio
async def test_admin_held_queue_result_is_nudged_to_create_confirmation_action() -> None:
    budget = RunBudget(max_tool_calls=5, max_replans=1)
    mcp = FakeMcp()
    gateway = ToolGateway(
        kb=FakeKb(),
        context=context("admin"),
        budget=budget,
        sink=MemorySink(),
        scope="job",
        mcp_client=mcp,
    )

    class Model(FinalBeforeActionModel):
        async def chat_with_tools(self, messages, tools):
            if self.round >= 3:
                self.round += 1
                if self.round >= 5:
                    return await self.final()
            return await super().chat_with_tools(messages, tools)

    model = Model()
    engine = ReActEngine(model=model, gateway=gateway, budget=budget)
    result = await engine.run(system_prompt="system", question="为什么排队？")

    assert model.saw_nudge is True
    assert [name for name, _ in mcp.calls] == ["get_job_status", "create_action_proposal"]
    assert "等待管理员确认" in result.answer


class FakeAlertGateway:
    allowlist = TOOL_ALLOWLISTS["alert"]

    def __init__(self, budget: RunBudget) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.budget = budget

    async def execute(self, name: str, arguments: dict[str, Any]) -> ToolObservation:
        self.budget.consume_tool()
        self.calls.append((name, arguments))
        if name == "list_alert_reports":
            data = {
                "count": 1,
                "items": [
                    {
                        "report_id": 12,
                        "job_no": "JOB20261108000001",
                        "content": "训练任务反复中断",
                        "status": "pending",
                    }
                ],
            }
        elif name == "get_device":
            data = {
                "device_id": 6,
                "device_code": "GPU-A01",
                "status": "fault",
            }
        elif name == "get_job_status":
            data = {
                "job_no": arguments["job_no"],
                "status": "failed",
                "pool_id": 3,
            }
        elif name == "search_knowledge":
            data = {"context": "报障转告警必须核实设备与故障现象 [1]"}
        elif name == "create_action_proposal":
            data = {
                "id": 10,
                "action_no": "ACT20261108ALERT001",
                "action_type": "alert_report_triage",
                "status": "pending_confirmation",
                "summary": "将报障 12 转为正式告警",
            }
        else:
            raise AssertionError(name)
        citations = (
            [{"ref_no": 1, "chunk_id": "c1", "document_id": 7, "document_name": "07_告警.md"}]
            if name == "search_knowledge"
            else []
        )
        return ToolObservation(tool_name=name, data=data, citations=citations)


class ScriptedAlertModel:
    def __init__(self) -> None:
        self.json_round = 0

    async def chat_json(self, messages):
        self.json_round += 1
        if self.json_round == 1:
            return {
                "plan": [
                    {
                        "tool": "list_alert_reports",
                        "arguments": {"status": "pending", "limit": 5},
                        "purpose": "定位真实报障",
                    },
                    {
                        "tool": "get_device",
                        "arguments": {"device_code": "GPU-A01"},
                        "purpose": "核实故障设备",
                    },
                ]
            }
        if self.json_round == 2:
            return {
                "plan": [
                    {
                        "tool": "get_job_status",
                        "arguments": {"job_no": "JOB20261108000001"},
                        "purpose": "依据报障真实 job_no 核对任务状态",
                    }
                ]
            }
        return {
            "decision": "propose",
            "action_type": "alert_report_triage",
            "target_ref": "12",
            "summary": "将报障 12 转为正式告警",
            "reason": "真实工单为待分诊，设备为故障状态，规则要求转告警 [1]",
            "payload": {
                "device_id": 6,
                "alert_type": "offline",
                "level": "critical",
                "note": "训练任务反复中断，设备故障",
            },
            "answer": "",
        }

    async def chat(self, messages):
        return "已创建处置单 ACT20261108ALERT001，确认后将报障转为正式告警。"


@pytest.mark.asyncio
async def test_langgraph_alert_closure_inspects_rag_and_proposes_confirmation() -> None:
    budget = RunBudget(max_tool_calls=5, max_replans=1)
    gateway = FakeAlertGateway(budget)
    sink = MemorySink()
    agent = AlertClosureAgent(
        llm=ScriptedAlertModel(),
        kb=FakeKb(),
        context=context(),
        budget=budget,
        sink=sink,
        gateway=gateway,
    )

    result = await agent.run("处理待分诊报障并核对设备")

    assert result.status == "succeeded"
    assert result.stop_reason == "confirmation_required"
    assert [name for name, _ in gateway.calls] == [
        "list_alert_reports",
        "get_device",
        "search_knowledge",
        "get_job_status",
        "create_action_proposal",
    ]
    assert gateway.calls[-1][1]["target_ref"] == "12"
    assert gateway.calls[-1][1]["payload"]["device_id"] == 6
    assert "ACT20261108ALERT001" in result.answer
    graph_events = [event for event in sink.events if event.get("kind") == "graph_node"]
    assert {event.get("node") for event in graph_events} == {
        "plan",
        "execute",
        "replan",
        "assess",
        "propose",
        "summarize",
    }
    assert any(
        event.get("node") == "replan"
        and isinstance(event.get("result"), dict)
        and event["result"].get("phase") == "completed"
        for event in graph_events
    )


class LowConfidenceRouterModel:
    async def chat_json(self, messages):
        return {"skill": "capacity_action", "confidence": 0.2, "task": "不确定"}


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
    assert result.route_skill == "capacity_action"
    assert result.stop_reason == "clarification_required"
    assert "容量扩容" in result.answer


def test_three_agents_have_expected_architectures_and_business_scope() -> None:
    assert list(AGENTS) == ["job", "alert", "operations"]
    assert AGENTS["job"].architecture == "react"
    assert AGENTS["alert"].architecture == "plan_execute"
    assert AGENTS["operations"].architecture == "router_skill"
    assert AGENTS["job"].name == "算力任务处置助手"
    assert AGENTS["alert"].name == "告警闭环助手"
    assert AGENTS["operations"].name == "智算云运营协同助手"
    assert [skill.key for skill in AGENTS["operations"].skills] == [
        "capacity_action",
        "reconciliation",
        "green_optimization",
    ]
    assert "get_energy_summary" in TOOL_ALLOWLISTS["green_optimization"]
    assert "create_optimization_proposal" in TOOL_ALLOWLISTS["green_optimization"]
    assert "create_action_proposal" not in TOOL_ALLOWLISTS["green_optimization"]
    assert all("create_action_proposal" in agent.tools for agent in AGENTS.values())
    assert all("search_knowledge" in agent.tools for agent in AGENTS.values())
    assert "diagnose_alert_report_demo" in AGENTS["alert"].tools
    assert "诊断设备告警类型" in AGENTS["alert"].sample_questions[0]


def test_action_and_mcp_routes_are_exposed() -> None:
    app = create_app()
    paths = set(app.openapi()["paths"])

    assert "/api/v1/agent-actions/{action_id}/confirm" in paths
    assert "/api/v1/agent-actions/{action_id}/reject" in paths
    assert "/api/v1/agent-actions" in paths
    assert "/api/v1/agent-tools/action-proposals" in paths
    assert "/api/v1/agent-tools/energy/summary" in paths
    assert "/api/v1/agent-actions/{action_id}/document.md" in paths
    assert "/api/v1/agents/{agent_key}/runs" in paths
    assert "/api/v1/agents/{agent_key}/runs/stream" in paths


@pytest.mark.asyncio
async def test_agent_stream_broadcasts_persisted_steps_before_final() -> None:
    class StreamingService:
        async def run(
            self,
            agent_key: str,
            payload: AgentRunIn,
            user: Any,
            access_token: str,
            *,
            trace_id: str,
            on_started,
            on_step,
        ):
            now = datetime.now()
            run = SimpleNamespace(
                id=18,
                agent_key=agent_key,
                architecture="react",
                question=payload.question,
                status="running",
                trace_id=trace_id,
                started_at=now,
            )
            await on_started(run)
            await on_step(
                SimpleNamespace(
                    id=31,
                    seq=1,
                    kind="tool_call",
                    node="job",
                    tool_name="get_job_status",
                    arguments={"job_no": "JOB20261108000001"},
                    result=None,
                    success=None,
                    elapsed_ms=None,
                    error_code=None,
                    error_message=None,
                    detail="模型选择调用 get_job_status",
                    created_at=now,
                )
            )
            final = {
                "id": 18,
                "agent_key": agent_key,
                "architecture": "react",
                "question": payload.question,
                "status": "succeeded",
                "route_skill": None,
                "plan": None,
                "final_answer": "真实结果",
                "citations": [],
                "trace_id": trace_id,
                "tool_call_count": 1,
                "replan_count": 0,
                "stop_reason": "model_final",
                "error_code": None,
                "error_message": None,
                "started_at": now.isoformat(),
                "finished_at": now.isoformat(),
                "created_at": now.isoformat(),
                "steps": [],
            }
            return SimpleNamespace(model_dump=lambda **_: final)

    events = [
        event
        async for event in _stream_agent_events(
            service=StreamingService(),
            agent_key="job",
            payload=AgentRunIn(question="查询任务"),
            user=SimpleNamespace(id=7),
            access_token="secret-token",
            trace_id="trace-stream",
            heartbeat_seconds=1,
        )
    ]

    assert [event["event"] for event in events] == ["started", "step", "final", "done"]
    assert events[1]["data"]["seq"] == 1
    assert events[1]["data"]["arguments"] == {"job_no": "JOB20261108000001"}
    assert events[2]["data"]["status"] == "succeeded"
    assert "secret-token" not in str(events)


@pytest.mark.asyncio
async def test_agent_stream_reports_error_without_done() -> None:
    class FailingService:
        async def run(self, *args, **kwargs):
            raise AppError("工具不可用", code=10503, http_status=503)

    events = [
        event
        async for event in _stream_agent_events(
            service=FailingService(),
            agent_key="job",
            payload=AgentRunIn(question="查询任务"),
            user=SimpleNamespace(id=7),
            access_token="secret-token",
            trace_id="trace-error",
            heartbeat_seconds=1,
        )
    ]

    assert [event["event"] for event in events] == ["error"]
    assert events[0]["data"] == {"code": 10503, "message": "工具不可用"}


def test_model_api_key_is_encrypted_at_rest() -> None:
    cipher = encrypt_api_key("sk-test-secret-value")

    assert "sk-test-secret-value" not in cipher
    assert decrypt_api_key(cipher) == "sk-test-secret-value"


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
                    "outputs": {"report": "Dify 绿色算力分析"},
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
        facts={"open_alerts": 3},
        focus="绿色算力优化",
    )

    assert captured["path"] == "/v1/workflows/run"
    inputs = captured["inputs"]
    assert isinstance(inputs["facts_json"], str)
    assert '"open_alerts": 3' in inputs["facts_json"]
    assert result["report"] == "Dify 绿色算力分析"
