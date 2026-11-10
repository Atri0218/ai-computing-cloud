"""Agent 2：LangGraph Plan & Execute 告警闭环助手。"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from app.agents.contracts import (
    AgentExecutionResult,
    BudgetExceededError,
    RunBudget,
    RunContext,
    StepSink,
    ToolExecutionError,
)
from app.agents.tool_gateway import ToolGateway
from app.agents.tool_specs import TOOL_SPECS
from app.services.kb import KbService
from app.services.kb_llm import LlmClient

ALERT_PLANNER_PROMPT = """你是智算云告警闭环 Planner，只输出 JSON：
{"plan":[{"tool":"工具名","arguments":{...},"purpose":"本步目的"}]}

可用读取工具：
- list_alert_reports：查询报障；arguments 可含 status、limit
- list_alerts：查询告警；arguments 可含 status、level、limit
- get_alert：必须传真实 alert_id
- get_device：必须传真实 device_code，仅在报障转告警需要确认设备时使用
- diagnose_alert_report_demo：开发演示模式下，用户没有设备信息但要求诊断时，
  传待分诊报障关联的真实 job_no；结果会明确标记 simulation=true
- get_job_status：报障必须传真实 job_no，用于核对关联任务状态和所属资源池
- search_knowledge：检索告警分诊、闭环和运维处置规则

规则：
1. 先查用户指向的真实工单或告警，再查相关规则；禁止返回行动动作。
2. 用户没有提供报障 ID、告警 ID、设备编码时，先查列表获得真实记录，不能编造 ID。
3. 最多 3 个读取步骤。工具参数必须来自用户输入或前一步真实观测。
4. 状态参数必须使用英文枚举：报障 pending/triaged/rejected，告警 open/resolved。
   禁止输出“待分诊”“未闭环”等中文枚举值。
5. 用户要求诊断告警类型、级别、设备和分诊说明，但没有提供设备编码时，
   在读取待分诊报障后优先调用 diagnose_alert_report_demo，job_no 用真实任务编号。
6. 不输出 JSON 之外的内容。
"""

ALERT_REPLANNER_PROMPT = """你是智算云告警闭环 Replanner，只输出 JSON：
{"plan":[{"tool":"工具名","arguments":{...},"purpose":"补查目的"}]}

你已看到真实工具结果。根据用户目标和观测结果，选择最多 1 个真正需要的补查工具：
- get_job_status：从报障列表取得真实 job_no 后，核对任务状态；
- get_device：从用户输入取得真实设备编码后，核对设备；
- diagnose_alert_report_demo：用户没有设备信息但要求演示诊断时使用；
- get_alert：从真实告警列表取得 alert_id 后，核对告警；
- list_alert_reports / list_alerts：仅在首次列表参数错误且需要重新查询时使用。

不得重复已成功且参数相同的调用，不得编造 ID；不需要补查时返回 {"plan":[]}。
状态参数必须使用英文枚举，不输出 JSON 之外的内容。
"""

ALERT_ASSESS_PROMPT = """你是智算云告警闭环决策器，只能依据输入中的真实工具结果。
只输出 JSON：
{
  "decision":"propose|clarify",
  "action_type":"alert_report_reject|alert_report_triage|alert_resolve",
  "target_ref":"真实报障或告警 ID",
  "summary":"动作摘要",
  "reason":"结合真实观测和 RAG 的理由",
  "payload":{},
  "answer":"decision=clarify 时给用户的追问"
}

动作参数约定：
- alert_report_reject：payload={"reason":"驳回理由"}；只用于待分诊报障。
- alert_report_triage：payload={"device_id":真实整数,"alert_type":"temp|load|offline|network",
  "level":"info|warning|critical","note":"分诊说明"}；设备必须已由 get_device 核实。
- alert_resolve：payload={}；只能处理真实 open 告警。

规则：
1. 不允许猜测工单 ID、告警 ID 或设备 ID。
2. 没有真实观测、缺少设备信息或故障依据不足时 decision=clarify。
3. 没有监控数据或维护完成证据时，不得以“设备已恢复”为由关闭告警；
   只有用户明确提供已完成处置并承担确认责任时才可提议关闭。
4. 若观测中存在 simulation=true 的演示诊断，可以在 reason 和 note 中明确标注
   “演示诊断”，并据此创建 alert_report_triage；不得把模拟设备说成实时监控结果。
5. 不输出 JSON 之外的文字。
"""

ALERT_SUMMARY_PROMPT = """你是智算云告警闭环助手。
根据真实观测、RAG 依据和已创建的待确认处置单总结本次处理。
必须说明：处置单号、将要执行的动作、业务影响、用户确认后才执行。
创建处置单不等于动作已经完成。工具失败时明确写“系统不可用”，不得声称闭环成功。
"""


class AlertState(TypedDict, total=False):
    question: str
    plan: list[dict[str, Any]]
    cursor: int
    observations: list[dict[str, Any]]
    citations: list[dict[str, Any]]
    failures: list[str]
    replanned: bool
    decision: dict[str, Any]
    proposal: dict[str, Any]
    final_answer: str
    status: str
    stop_reason: str
    error_code: str | None


GRAPH_NODE_META = {
    "plan": ("规划", "由 Planner 拆出真实业务检查与 RAG 步骤"),
    "execute": ("执行", "逐个读取报障、任务、设备和规则事实"),
    "replan": ("重规划", "根据前序真实结果补充依赖查询"),
    "assess": ("评估", "依据观测与 RAG 决定驳回、转告警或关闭"),
    "propose": ("提议", "创建待人工确认的告警闭环处置单"),
    "summarize": ("汇总", "结合真实事实和处置单生成最终答复"),
}


class AlertClosureAgent:
    key = "alert"
    architecture = "plan_execute"

    def __init__(
        self,
        *,
        llm: LlmClient,
        kb: KbService,
        context: RunContext,
        budget: RunBudget,
        sink: StepSink,
        gateway: ToolGateway | None = None,
        business_prompt: str | None = None,
        knowledge_enabled: bool = True,
    ) -> None:
        self._llm = llm
        self._budget = budget
        self._sink = sink
        self._business_prompt = business_prompt
        self._gateway = gateway or ToolGateway(
            kb=kb,
            context=context,
            budget=budget,
            sink=sink,
            scope="alert",
            knowledge_enabled=knowledge_enabled,
        )
        self._graph = self._build_graph()

    def _build_graph(self):
        graph = StateGraph(AlertState)
        graph.add_node("plan", self._traced_node("plan", self._plan))
        graph.add_node("execute", self._traced_node("execute", self._execute))
        graph.add_node("replan", self._traced_node("replan", self._replan))
        graph.add_node("assess", self._traced_node("assess", self._assess))
        graph.add_node("propose", self._traced_node("propose", self._propose))
        graph.add_node("summarize", self._traced_node("summarize", self._summarize))
        graph.add_edge(START, "plan")
        graph.add_edge("plan", "execute")
        graph.add_conditional_edges(
            "execute",
            self._after_execute,
            {"execute": "execute", "replan": "replan", "assess": "assess"},
        )
        graph.add_edge("replan", "execute")
        graph.add_conditional_edges(
            "assess",
            self._after_assess,
            {"propose": "propose", "summarize": "summarize"},
        )
        graph.add_edge("propose", "summarize")
        graph.add_edge("summarize", END)
        return graph.compile()

    def _traced_node(
        self,
        name: str,
        handler: Callable[[AlertState], Awaitable[AlertState]],
    ) -> Callable[[AlertState], Awaitable[AlertState]]:
        """把 LangGraph 节点生命周期作为可观察步骤推送。

        只记录节点开始、完成、变更字段和失败，不记录模型内部思维过程。前端据此
        实时点亮 Plan → Execute → Replan → Assess → Propose → Summarize 图。
        """
        label, description = GRAPH_NODE_META[name]

        async def traced(state: AlertState) -> AlertState:
            await self._sink.emit(
                kind="graph_node",
                node=name,
                result={"phase": "started", "label": label},
                detail=f"LangGraph 进入 {label} 节点：{description}",
            )
            try:
                update = await handler(state)
            except Exception as exc:
                await self._sink.emit(
                    kind="graph_node",
                    node=name,
                    result={"phase": "failed", "label": label},
                    success=False,
                    error_code="graph_node_failed",
                    error_message=str(exc)[:512],
                    detail=f"LangGraph {label} 节点执行失败，后续步骤不会伪装成功",
                )
                raise
            await self._sink.emit(
                kind="graph_node",
                node=name,
                result={
                    "phase": "completed",
                    "label": label,
                    "changed_fields": sorted(str(key) for key in update),
                },
                success=True,
                detail=f"LangGraph 完成 {label} 节点",
            )
            return update

        return traced

    async def run(self, question: str) -> AgentExecutionResult:
        state = await self._graph.ainvoke(
            {
                "question": question,
                "plan": [],
                "cursor": 0,
                "observations": [],
                "citations": [],
                "failures": [],
                "replanned": False,
                "status": "running",
                "error_code": None,
            },
            config={"recursion_limit": 32},
        )
        return AgentExecutionResult(
            status=state.get("status", "failed"),
            answer=state.get("final_answer") or "告警闭环任务没有产生可交付结果。",
            stop_reason=state.get("stop_reason", "unknown"),
            plan=state.get("plan"),
            citations=state.get("citations", []),
            error_code=state.get("error_code"),
        )

    async def _plan(self, state: AlertState) -> AlertState:
        decision = await self._llm.chat_json(
            [
                {"role": "system", "content": ALERT_PLANNER_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"用户要求：{state['question']}\n"
                        f"管理员业务要求：{self._business_prompt or '无'}"
                    ),
                },
            ]
        )
        plan = self._validated_read_steps(decision.get("plan"))
        if not any(step["tool"] != "search_knowledge" for step in plan):
            plan.insert(
                0,
                {
                    "tool": "list_alert_reports",
                    "arguments": {"status": "pending", "limit": 10},
                    "purpose": "查找真实待分诊报障",
                },
            )
        business_steps = [step for step in plan if step["tool"] != "search_knowledge"][:2]
        rag_steps = [step for step in plan if step["tool"] == "search_knowledge"][:1]
        plan = [
            *business_steps,
            *(
                rag_steps
                or [
                    {
                        "tool": "search_knowledge",
                        "arguments": {"query": "告警分诊、报障驳回和告警闭环处置规则"},
                        "purpose": "检索本 Skill 独立知识范围",
                    }
                ]
            ),
        ]
        await self._sink.emit(
            kind="plan",
            node="plan",
            result={"steps": plan},
            success=True,
            detail=f"Planner 拆出 {len(plan)} 个检查与 RAG 步骤",
        )
        return {"plan": plan, "cursor": 0}

    def _validated_read_steps(self, raw: object) -> list[dict[str, Any]]:
        if not isinstance(raw, list):
            return []
        allowed = {
            "list_alert_reports",
            "list_alerts",
            "get_alert",
            "get_device",
            "diagnose_alert_report_demo",
            "get_job_status",
            "search_knowledge",
        }
        steps: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            tool = str(item.get("tool") or "")
            if tool not in allowed or tool not in TOOL_SPECS:
                continue
            arguments = item.get("arguments")
            if not isinstance(arguments, dict):
                arguments = {}
            try:
                TOOL_SPECS[tool].args_model.model_validate(arguments)
            except ValidationError:
                continue
            steps.append(
                {
                    "tool": tool,
                    "arguments": arguments,
                    "purpose": str(item.get("purpose") or "检查真实告警事实")[:200],
                }
            )
        return steps[:2]

    async def _execute(self, state: AlertState) -> AlertState:
        plan = state.get("plan", [])
        cursor = int(state.get("cursor", 0))
        if cursor >= len(plan):
            return {"cursor": cursor}
        step = plan[cursor]
        tool = str(step["tool"])
        try:
            observation = await self._gateway.execute(tool, dict(step.get("arguments") or {}))
            item = {
                "tool": tool,
                "purpose": step.get("purpose"),
                "ok": True,
                "data": observation.data,
            }
            await self._sink.emit(
                kind="observe",
                node="inspect",
                tool_name=tool,
                result={"accepted": True},
                success=True,
                detail="LangGraph 读取真实告警业务事实",
            )
            return {
                "cursor": cursor + 1,
                "observations": [*state.get("observations", []), item],
                "citations": [*state.get("citations", []), *observation.citations],
            }
        except BudgetExceededError as exc:
            return {
                "cursor": cursor + 1,
                "status": "stopped",
                "stop_reason": "tool_budget_exceeded",
                "error_code": exc.code,
                "failures": [*state.get("failures", []), exc.message],
            }
        except ToolExecutionError as exc:
            return {
                "cursor": cursor + 1,
                "failures": [
                    *state.get("failures", []),
                    f"{tool}: {exc.message}",
                ],
                "observations": [
                    *state.get("observations", []),
                    {
                        "tool": tool,
                        "purpose": step.get("purpose"),
                        "ok": False,
                        "error": exc.message,
                    },
                ],
            }

    def _after_execute(self, state: AlertState) -> str:
        if state.get("status") == "stopped":
            return "assess"
        if int(state.get("cursor", 0)) < len(state.get("plan", [])):
            return "execute"
        return "assess" if state.get("replanned") else "replan"

    async def _replan(self, state: AlertState) -> AlertState:
        if not self._budget.consume_replan():
            return {"replanned": True}
        remaining = max(0, self._budget.max_tool_calls - self._budget.tool_calls - 1)
        if remaining <= 0:
            return {"replanned": True}
        facts = json.dumps(state.get("observations", []), ensure_ascii=False, default=str)
        decision = await self._llm.chat_json(
            [
                {"role": "system", "content": ALERT_REPLANNER_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"用户要求：{state['question']}\n"
                        f"真实观测：{facts}\n"
                        f"失败：{state.get('failures', [])}"
                    ),
                },
            ]
        )
        additions = self._validated_read_steps(decision.get("plan"))
        additions = [step for step in additions if step["tool"] != "search_knowledge"]
        additions = additions[:remaining]
        if not additions:
            return {"replanned": True}
        await self._sink.emit(
            kind="replan",
            node="replan",
            result={"added_steps": additions},
            success=True,
            detail="Replanner 根据前一步真实结果补充依赖查询",
        )
        return {
            "plan": [*state.get("plan", []), *additions],
            "replanned": True,
        }

    async def _assess(self, state: AlertState) -> AlertState:
        if state.get("status") == "stopped" or not state.get("observations"):
            return {
                "decision": {"decision": "clarify", "answer": "告警工具不可用，无法继续处置。"},
                "final_answer": "系统当前不可用，未创建任何处置单，也没有声称告警已闭环。",
                "status": "stopped" if state.get("status") == "stopped" else "failed",
                "stop_reason": state.get("stop_reason", "tool_unavailable"),
                "error_code": state.get("error_code", "tool_unavailable"),
            }
        facts = json.dumps(state.get("observations", []), ensure_ascii=False, default=str)
        decision = await self._llm.chat_json(
            [
                {"role": "system", "content": ALERT_ASSESS_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"用户要求：{state['question']}\n"
                        f"真实工具观测：{facts}\n"
                        f"失败记录：{state.get('failures', [])}"
                    ),
                },
            ]
        )
        if decision.get("decision") != "propose":
            return {
                "decision": decision,
                "final_answer": str(
                    decision.get("answer")
                    or "现有信息不足，请补充真实报障 ID、告警 ID 或设备编码。"
                ),
                "status": "succeeded",
                "stop_reason": "clarification_required",
            }
        await self._sink.emit(
            kind="decision",
            node="assess",
            result={
                "decision": "propose",
                "action_type": decision.get("action_type"),
                "target_ref": decision.get("target_ref"),
            },
            success=True,
            detail="模型依据真实观测选择告警闭环动作",
        )
        return {"decision": decision}

    def _after_assess(self, state: AlertState) -> str:
        if state.get("decision", {}).get("decision") == "propose":
            return "propose"
        return "summarize"

    async def _propose(self, state: AlertState) -> AlertState:
        decision = state.get("decision", {})
        payload = {
            "action_type": decision.get("action_type"),
            "target_ref": str(decision.get("target_ref") or ""),
            "summary": str(decision.get("summary") or "告警闭环处置"),
            "reason": str(decision.get("reason") or ""),
            "payload": decision.get("payload") or {},
        }
        try:
            observation = await self._gateway.execute("create_action_proposal", payload)
            return {
                "proposal": observation.data,
                "stop_reason": "confirmation_required",
                "status": "succeeded",
            }
        except BudgetExceededError as exc:
            return {
                "status": "stopped",
                "stop_reason": "tool_budget_exceeded",
                "error_code": exc.code,
                "failures": [*state.get("failures", []), exc.message],
            }
        except ToolExecutionError as exc:
            return {
                "status": "failed",
                "stop_reason": "action_proposal_failed",
                "error_code": exc.code,
                "failures": [*state.get("failures", []), f"create_action_proposal: {exc.message}"],
            }

    async def _summarize(self, state: AlertState) -> AlertState:
        proposal = state.get("proposal")
        facts = json.dumps(state.get("observations", []), ensure_ascii=False, default=str)
        prompt = (
            f"用户要求：{state['question']}\n"
            f"真实观测：{facts}\n"
            f"失败：{state.get('failures', [])}\n"
            f"待确认处置单：{json.dumps(proposal, ensure_ascii=False, default=str)}"
        )
        answer = await self._llm.chat(
            [
                {"role": "system", "content": ALERT_SUMMARY_PROMPT},
                {"role": "user", "content": prompt},
            ]
        )
        status = state.get("status", "succeeded")
        stop_reason = state.get("stop_reason", "completed")
        if not proposal and status == "succeeded" and stop_reason != "clarification_required":
            status = "failed"
            stop_reason = "no_action_proposal"
        return {
            "final_answer": answer,
            "status": status,
            "stop_reason": stop_reason,
        }
