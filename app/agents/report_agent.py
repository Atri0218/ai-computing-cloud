"""Agent 2：LangGraph Plan & Execute 月度运营报告。"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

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
from app.services.agent_tools import previous_month
from app.services.kb import KbService
from app.services.kb_llm import LlmClient

PLANNER_PROMPT = """你是智算云月度运营报告 Planner。根据用户要求生成可执行计划。
只输出 JSON：
{"plan":[{"tool":"工具名","arguments":{...},"purpose":"该步目的"}]}

可用工具：
- get_billing_summary：必须传 month
- get_job_type_breakdown：必须传 month
- get_alert_summary：必须传 month
- search_knowledge：查询本月报告的统计口径与业务定义
- run_dify_report_workflow：Dify 叙述生成，arguments 只需 focus，事实由 Executor 从前面结果注入

要求：
1. 计划必须覆盖账单、任务类型结构、告警和报告口径查询，再调用 Dify。
2. month 必须使用新的显式值，不可写“上月”。
3. arguments 必须符合工具用途，不得编造业务数字。
4. 不输出 JSON 之外内容。
"""


REPLANNER_PROMPT = """你是月度运营报告 Replanner。
执行结果缺少必要数据时，只补充最小必要步骤。只输出 JSON：
{"plan":[{"tool":"工具名","arguments":{...},"purpose":"补查目的"}]}
不得重复已经成功的同一查询；不得编造数据；无法补查时返回 {"plan":[]}。
"""


SUMMARY_PROMPT = """你是智算云运营报告撰写器。
只能使用给定的真实工具结果与 RAG 资料。规则：
1. 所有数字逐项来自输入；缺失项明确写“数据缺失/工具不可用”，不能猜。
2. Dify 的输出可以作为叙述素材，但其中的数字仍必须与工具事实一致。
3. 报告包含：收入与订单、任务类型结构、告警情况、结论与建议。
4. 知识规则标注 [编号]；业务实时数据不伪造引用。
5. 不展示内部思维过程，只交付报告。
"""


class ReportState(TypedDict, total=False):
    question: str
    month: str
    plan: list[dict[str, Any]]
    cursor: int
    observations: dict[str, Any]
    citations: list[dict[str, Any]]
    failures: list[str]
    missing: list[str]
    replanned: bool
    final_answer: str
    stop_reason: str
    status: str
    error_code: str | None


def extract_month(question: str, *, today: date | None = None) -> str:
    explicit = re.search(r"(20\d{2})-(0[1-9]|1[0-2])", question)
    if explicit:
        return explicit.group(0)
    return previous_month(today)


class ReportAgent:
    key = "report"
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
        self._context = context
        self._budget = budget
        self._sink = sink
        self._business_prompt = business_prompt
        self._gateway = gateway or ToolGateway(
            kb=kb,
            context=context,
            budget=budget,
            sink=sink,
            scope="report",
            knowledge_enabled=knowledge_enabled,
        )
        self._graph = self._build_graph()

    def _build_graph(self):
        """真实 LangGraph：plan → execute → validate → replan/summarize。"""
        graph = StateGraph(ReportState)
        graph.add_node("plan", self._plan)
        graph.add_node("execute", self._execute)
        graph.add_node("replan", self._replan)
        graph.add_node("summarize", self._summarize)
        graph.add_edge(START, "plan")
        graph.add_edge("plan", "execute")
        graph.add_conditional_edges(
            "execute",
            self._next_after_execute,
            {
                "execute": "execute",
                "replan": "replan",
                "summarize": "summarize",
            },
        )
        graph.add_edge("replan", "execute")
        graph.add_edge("summarize", END)
        return graph.compile()

    async def run(self, question: str) -> AgentExecutionResult:
        state = await self._graph.ainvoke(
            {
                "question": question,
                "month": extract_month(question),
                "plan": [],
                "cursor": 0,
                "observations": {},
                "citations": [],
                "failures": [],
                "missing": [],
                "replanned": False,
                "status": "running",
                "error_code": None,
            },
            config={"recursion_limit": 32},
        )
        return AgentExecutionResult(
            status=state.get("status", "failed"),
            answer=state.get("final_answer") or "报告生成失败：没有取得可交付结果。",
            stop_reason=state.get("stop_reason", "unknown"),
            plan=state.get("plan"),
            citations=state.get("citations", []),
            error_code=state.get("error_code"),
        )

    async def _plan(self, state: ReportState) -> ReportState:
        prompt = (
            f"今天日期：{date.today().isoformat()}\n"
            f"报告月份：{state['month']}\n"
            f"用户要求：{state['question']}\n"
            f"管理员业务要求：{self._business_prompt or '无补充要求'}\n"
            "请生成月度报告计划。"
        )
        decision = await self._llm.chat_json(
            [{"role": "system", "content": PLANNER_PROMPT}, {"role": "user", "content": prompt}]
        )
        plan = self._validated_steps(decision.get("plan"), month=state["month"])
        if not plan:
            raise ToolExecutionError("invalid_plan", "Planner 没有生成可执行计划")
        # Dify 是固定的低代码集成步骤，但必须在业务事实之后执行。即使模型漏写，
        # 也把它补在计划尾部；模型仍负责选择并生成其他业务工具及其参数。
        if (
            not any(step["tool"] == "run_dify_report_workflow" for step in plan)
            and len(plan) < self._budget.max_tool_calls
        ):
            plan.append(
                {
                    "tool": "run_dify_report_workflow",
                    "arguments": {"focus": "运营概况与异常说明"},
                    "purpose": "使用真实工具事实调用 Dify 生成报告叙述",
                }
            )
        await self._sink.emit(
            kind="plan",
            node="plan",
            result={"month": state["month"], "steps": plan},
            success=True,
            detail=f"Planner 拆出 {len(plan)} 个步骤",
        )
        return {"plan": plan, "cursor": 0}

    def _validated_steps(self, raw: object, *, month: str) -> list[dict[str, Any]]:
        if not isinstance(raw, list):
            return []
        steps: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            tool = str(item.get("tool") or "")
            if tool not in self._gateway.allowlist or tool not in TOOL_SPECS:
                continue
            arguments = item.get("arguments")
            if not isinstance(arguments, dict):
                arguments = {}
            if "month" in TOOL_SPECS[tool].args_model.model_fields:
                arguments["month"] = month
            steps.append(
                {
                    "tool": tool,
                    "arguments": arguments,
                    "purpose": str(item.get("purpose") or "执行计划步骤")[:200],
                }
            )
        return steps[: self._budget.max_tool_calls]

    async def _execute(self, state: ReportState) -> ReportState:
        plan = list(state.get("plan", []))
        cursor = int(state.get("cursor", 0))
        if cursor >= len(plan):
            return {"cursor": cursor}
        step = plan[cursor]
        tool = str(step["tool"])
        arguments = dict(step.get("arguments") or {})
        if tool == "run_dify_report_workflow":
            arguments["facts"] = state.get("observations", {})
            arguments.setdefault("focus", step.get("purpose") or "运营概况与异常说明")
        try:
            observation = await self._gateway.execute(tool, arguments)
        except BudgetExceededError as exc:
            return {
                "cursor": cursor + 1,
                "status": "stopped",
                "stop_reason": "tool_budget_exceeded",
                "error_code": exc.code,
                "failures": [*state.get("failures", []), exc.message],
                "missing": [*state.get("missing", []), tool],
            }
        except ToolExecutionError as exc:
            return {
                "cursor": cursor + 1,
                "failures": [
                    *state.get("failures", []),
                    f"{tool}: {exc.message}",
                ],
                "missing": [*state.get("missing", []), tool],
            }
        observations = dict(state.get("observations", {}))
        observations[tool] = observation.data
        citations = [*state.get("citations", []), *observation.citations]
        await self._sink.emit(
            kind="observe",
            node="validate",
            tool_name=tool,
            result={"accepted": True},
            success=True,
            detail=f"观察 {tool} 结果并更新报告事实",
        )
        return {
            "cursor": cursor + 1,
            "observations": observations,
            "citations": citations,
            "missing": [item for item in state.get("missing", []) if item != tool],
        }

    def _next_after_execute(self, state: ReportState) -> str:
        if state.get("status") == "stopped":
            return "summarize"
        required = {
            "get_billing_summary",
            "get_job_type_breakdown",
            "get_alert_summary",
            "search_knowledge",
        }
        missing = sorted(required - set(state.get("observations", {})))
        can_replan = self._budget.replans < self._budget.max_replans
        plan = state.get("plan", [])
        cursor = int(state.get("cursor", 0))
        if cursor < len(plan) and plan[cursor]["tool"] == "run_dify_report_workflow":
            if missing and not state.get("replanned") and can_replan:
                return "replan"
            return "execute"
        if cursor < len(plan):
            return "execute"
        if missing and not state.get("replanned") and can_replan:
            return "replan"
        return "summarize"

    async def _replan(self, state: ReportState) -> ReportState:
        if not self._budget.consume_replan():
            return {"replanned": True}
        required = {
            "get_billing_summary",
            "get_job_type_breakdown",
            "get_alert_summary",
            "search_knowledge",
        }
        missing = sorted(required - set(state.get("observations", {})))
        decision = await self._llm.chat_json(
            [
                {"role": "system", "content": REPLANNER_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"缺失：{missing}\n"
                        f"已成功：{list(state.get('observations', {}))}\n"
                        f"失败：{state.get('failures', [])}\n"
                        f"月份：{state['month']}"
                    ),
                },
            ]
        )
        additions = self._validated_steps(decision.get("plan"), month=state["month"])
        # 重规划阶段不得调用 Dify，避免挤掉业务补查。
        additions = [item for item in additions if item["tool"] != "run_dify_report_workflow"]
        current_plan = list(state.get("plan", []))
        trailing_dify = [
            item for item in current_plan if item["tool"] == "run_dify_report_workflow"
        ]
        current_non_dify = [
            item for item in current_plan if item["tool"] != "run_dify_report_workflow"
        ]
        available = max(
            0,
            self._budget.max_tool_calls - len(current_non_dify) - len(trailing_dify),
        )
        additions = additions[:available]
        replanned_plan = [*current_non_dify, *additions, *trailing_dify]
        await self._sink.emit(
            kind="replan",
            node="replan",
            result={"missing": missing, "added_steps": additions},
            success=True,
            detail="Validator 发现数据缺口并触发一次补查",
        )
        return {
            "plan": replanned_plan,
            "replanned": True,
        }

    async def _summarize(self, state: ReportState) -> ReportState:
        observations = state.get("observations", {})
        facts_text = json.dumps(observations, ensure_ascii=False, default=str)
        prompt = (
            f"报告月份：{state['month']}\n"
            f"真实工具结果：\n{facts_text}\n"
            f"失败记录：{state.get('failures', [])}\n"
            f"管理员业务要求：{self._business_prompt or '无补充要求'}\n"
            "请交付最终报告。"
        )
        answer = await self._llm.chat(
            [{"role": "system", "content": SUMMARY_PROMPT}, {"role": "user", "content": prompt}]
        )
        failures = state.get("failures", [])
        if failures:
            answer = (
                "注意：部分工具或 Dify 工作流不可用，下列报告只使用成功返回的真实数据，"
                "缺失项没有补造。\n\n" + answer
            )
        budget_stopped = state.get("status") == "stopped"
        return {
            "final_answer": answer,
            "status": "stopped" if budget_stopped else "succeeded",
            "stop_reason": (
                "tool_budget_exceeded"
                if budget_stopped
                else ("completed_with_failures" if failures else "report_completed")
            ),
            "error_code": "tool_budget_exceeded" if budget_stopped else None,
        }
