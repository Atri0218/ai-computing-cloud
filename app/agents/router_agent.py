"""Agent 3：Router + Skill 智算云运营协同助手。"""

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
    "capacity_action": {
        "name": "容量扩容",
        "roles": {"admin", "operator"},
        "description": "资源池容量缺口、扩容依据、扩容申请与审批交接。",
        "prompt": (
            "你是智算云容量扩容 Skill。用户要求根据历史订单预测时，必须先调用 "
            "forecast_capacity_demand，pool_id 使用用户提供的真实资源池 ID，"
            "history_days 默认 30，horizon_days 默认 7；不得用订单金额心算代替预测工具。"
            "随后调用 get_pool_status(pool_id) 查询同一资源池的当前总量和余量，"
            "再调用 search_knowledge 检索扩容、安全余量和审批规则。"
            "比较 forecast_peak_gpu 与 total_gpu：只有预测峰值超过总容量、"
            "forecast result 的 capacity_gap 大于 0 时才调用 create_action_proposal "
            "创建 capacity_request；预测容量充足或 insufficient_data=true 时不得创建扩容单。"
            "缺 pool_id 时先追问。target_ref 使用真实 pool_id，payload 必须包含 "
            "requested_gpu、available_gpu、used_gpu、total_gpu 和 shortage_evidence；"
            "requested_gpu 使用 capacity_gap，shortage_evidence 必须包含预测峰值、"
            "历史订单数、趋势、置信度和 simulation 标记。"
            "模拟订单必须明确写“演示预测”，不能声称是生产预测。"
            "绝不能修改资源池总量，也不能声称服务器已经上架；处置单只是扩容申请。"
        ),
    },
    "reconciliation": {
        "name": "账单对账",
        "roles": {"admin", "operator"},
        "description": "任务与订单核对、金额疑点、计费口径和对账异常单。",
        "prompt": (
            "你是智算云账单对账 Skill。先调用 get_job_status 和 get_job_billing 查询同一任务的"
            "真实状态与订单，再调用 search_knowledge 检索计费、退款和结算规则。"
            "缺少任务编号或真实金额差异无法确认时追问。确认存在疑点后只能调用 "
            "create_action_proposal 创建 reconciliation_ticket：target_ref 使用真实 job_no，"
            "payload 记录 issue、expected_amount、actual_amount 和 order_nos。"
            "不得修改订单金额或伪造退款结果。"
        ),
    },
    "green_optimization": {
        "name": "绿色算力优化",
        "roles": {"admin", "operator"},
        "description": "资源池利用率、PUE、能耗分析和可下载的资源优化建议书。",
        "prompt": (
            "你是智算云绿色算力优化 Skill。工具预算固定为 5 次，请严格按以下五次执行："
            "①get_pool_status 查询全部资源池的真实 GPU/CPU 利用率和余量；"
            "②get_energy_summary 查询最近 30 天全数据中心 PUE、能耗和碳排趋势；"
            "③search_knowledge 检索资源调度、容量利用和能效优化规则，且只检索一次；"
            "④run_dify_report_workflow 生成优化分析补充；"
            "⑤create_optimization_proposal 生成 Markdown 格式的资源优化建议书。"
            "不得用不同 query 再次检索知识库，否则会挤掉生成建议书的额度。"
            "能效数据是全数据中心口径，不能声称 PUE 属于某个资源池。"
            "建议必须基于真实利用率和能效结果，不得自动迁移任务或修改资源池。"
        ),
    },
}


ROUTER_PROMPT = """你是智算云运营协同路由器。
根据用户目标，从给定 Skill 中选一个。只输出 JSON：
{"skill":"capacity_action|reconciliation|green_optimization","confidence":0到1,"task":"一句话任务摘要"}
规则：
1. 不得输出 JSON 以外的文字，不执行工具，不声称已经查询。
2. 容量不足、申请 GPU/CPU 扩容选择 capacity_action。
3. 任务金额、订单、退款或结算疑点选择 reconciliation。
4. 资源池利用率、PUE、能耗、资源浪费或绿色优化选择 green_optimization。
5. confidence 低于 0.55 时降低置信度，系统会要求用户澄清。
"""

ROUTER_BUSINESS_PROMPT = """面向智算云运营人员完成真实业务协同。
容量扩容和账单对账使用 create_action_proposal 创建待确认处置单；
绿色算力优化使用 create_optimization_proposal 生成 Markdown 建议书，
不得自动迁移任务或修改资源池配置。
进入 Skill 后必须使用真实工具和独立知识库。不得直接修改业务数据，
不得声称处置单已经执行，不得跨 Skill 使用工具或知识范围。"""


class RouterAgent:
    key = "operations"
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
            raise PermissionError("当前角色没有可用的运营协同 Skill")
        catalog = "\n".join(
            f"- {key}: {value['name']}；{value['description']}" for key, value in available.items()
        )
        decision = await self._llm.chat_json(
            [
                {"role": "system", "content": ROUTER_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"可用 Skill：\n{catalog}\n\n"
                        f"可选路由提示：{skill_hint or '无'}\n用户目标：{question}"
                    ),
                },
            ]
        )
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
                    "我还不能确定应该进入哪个运营 Skill。请说明是"
                    "“容量扩容”“账单对账”还是“绿色算力优化”。"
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
