"""Agent 3：Router + Skill。"""

from __future__ import annotations

from typing import Protocol

from app.agents.contracts import AgentExecutionResult, RunBudget, RunContext, StepSink
from app.agents.react_engine import ReActEngine
from app.agents.tool_gateway import ToolGateway
from app.services.kb import KbService
from app.services.kb_llm import LlmClient


class JsonDecisionModel(Protocol):
    async def chat_json(self, messages: list[dict[str, str]]) -> dict[str, object]: ...


SKILLS: dict[str, dict[str, object]] = {
    "job_ops": {
        "name": "算力作业诊断",
        "roles": {"admin", "operator", "scheduler", "customer"},
        "description": "任务状态、排队原因、资源池余量、失败诊断和作业生命周期。",
        "prompt": (
            "你是智算云算力作业诊断 Skill。只回答算力任务、调度队列和资源池问题。"
            "必须先查询真实任务状态，再检索作业规则。没有任务编号时反问。"
            "不得引用账单或设备告警知识范围。"
        ),
    },
    "billing": {
        "name": "账单服务",
        "roles": {"admin", "operator", "customer"},
        "description": "订单、账单、钱包、结算、计费和套餐规则。",
        "prompt": (
            "你是智算云账单服务 Skill。只回答算力计费、任务订单、钱包和结算问题。"
            "实时金额必须查账单工具，规则查账单知识范围；不得引用任务调度或告警知识。"
            "缺少查询周期时按上下文判断，仍无法确定就反问。"
        ),
    },
    "alert_ops": {
        "name": "告警分诊",
        "roles": {"admin", "operator", "scheduler"},
        "description": "设备运行告警、严重级别和报障处置口径。",
        "prompt": (
            "你是智算云告警分诊 Skill。只回答设备过温、负载、宕机、网络告警问题。"
            "实时告警必须查工具，处置建议必须检索对应知识范围。"
            "不得引用任务调度或账单知识。"
        ),
    },
}


ROUTER_PROMPT = """你是智算云内部业务路由器。
根据用户问题，从给定 Skill 中选一个。只输出 JSON：
{"skill":"job_ops|billing|alert_ops","confidence":0到1,"task":"一句话任务摘要"}
规则：
1. 不得输出 JSON 以外的文字。
2. 多业务混合时选择用户最需要先解决的主任务。
3. 无法判断或 confidence 低于 0.55 时仍选择最接近的 Skill，但降低 confidence。
4. 你不执行工具，也不能声称已经查询。
"""

ROUTER_BUSINESS_PROMPT = """面向智算云平台员工处理内部业务问题。
进入 Skill 后必须使用真实工具查询，再结合该 Skill 的独立知识库回答。
任务编号、月份或告警级别不足时先追问；不得跨 Skill 使用工具或知识范围。"""


class RouterAgent:
    key = "router"
    architecture = "router_skill"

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
        self._kb = kb
        self._context = context
        self._budget = budget
        self._sink = sink
        self._gateway = gateway
        self._business_prompt = business_prompt
        self._knowledge_enabled = knowledge_enabled

    async def run(self, question: str, *, skill_hint: str | None = None) -> AgentExecutionResult:
        available = {
            key: value for key, value in SKILLS.items() if self._context.role in value["roles"]
        }
        if not available:
            raise PermissionError("当前角色没有可用的业务 Skill")
        catalog = "\n".join(
            f"- {key}: {value['name']}；{value['description']}" for key, value in available.items()
        )
        messages = [
            {"role": "system", "content": ROUTER_PROMPT},
            {
                "role": "user",
                "content": (
                    f"可用 Skill：\n{catalog}\n\n"
                    f"可选路由提示：{skill_hint or '无'}\n用户问题：{question}"
                ),
            },
        ]
        decision = await self._llm.chat_json(messages)
        skill = str(decision.get("skill") or "")
        try:
            confidence = float(decision.get("confidence", 0))
        except (TypeError, ValueError):
            confidence = 0.0
        if skill not in available:
            raise PermissionError("Router 选择了当前角色不可用的 Skill")
        await self._sink.emit(
            kind="route",
            node="router",
            result={
                "skill": skill,
                "confidence": confidence,
                "task": decision.get("task"),
            },
            success=True,
            detail=f"模型选择 {skill} Skill",
        )
        if confidence < 0.55:
            return AgentExecutionResult(
                status="succeeded",
                answer=(
                    "我还不能确定应该进入哪个业务 Skill。请补充你要处理的是"
                    "“作业任务”“账单结算”还是“设备告警”。"
                ),
                stop_reason="clarification_required",
                route_skill=skill,
                error_code="low_route_confidence",
            )

        gateway = self._gateway
        if gateway is None:
            gateway = ToolGateway(
                kb=self._kb,
                context=self._context,
                budget=self._budget,
                sink=self._sink,
                scope=skill,
                knowledge_enabled=self._knowledge_enabled,
            )
        else:
            gateway.switch_scope(skill)
        prompt = str(available[skill]["prompt"])
        if self._business_prompt:
            prompt = f"{prompt}\n\n平台管理员补充要求：\n{self._business_prompt}"
        engine = ReActEngine(model=self._llm, gateway=gateway, budget=self._budget)
        result = await engine.run(system_prompt=prompt, question=question)
        result.route_skill = skill
        return result
