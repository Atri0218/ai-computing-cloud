"""三个业务 Agent 与 Router Skill 的静态注册表。"""

from __future__ import annotations

from app.agents.tool_specs import TOOL_ALLOWLISTS, TOOL_SPECS
from app.schemas.agent import AgentInfo, AgentSkillInfo

AGENTS: dict[str, AgentInfo] = {
    "service": AgentInfo(
        key="service",
        name="算力作业诊断助手",
        architecture="react",
        description=(
            "诊断算力作业排队、运行异常和失败原因；先查任务状态，再查所属资源池余量，"
            "最后检索调度与故障处置规则。"
        ),
        roles=["admin", "operator", "scheduler", "customer"],
        tools=sorted(TOOL_ALLOWLISTS["service"]),
        sample_questions=[
            "我的 GPU 训练任务 JOB20261108000001 为什么一直排队？",
            "JOB20261108000001 运行失败，应该检查资源池还是作业配置？",
            "帮我诊断 JOB20261108000001 当前运行状态和资源余量。",
        ],
    ),
    "report": AgentInfo(
        key="report",
        name="月初智算运营报告助手",
        architecture="plan_execute",
        description=(
            "LangGraph Planner 拆解智算中心月报：账单收入、训练/推理/数据任务结构、"
            "设备告警和经营建议；数据缺口时再规划补查。"
        ),
        roles=["admin", "operator"],
        tools=sorted(TOOL_ALLOWLISTS["report"]),
        sample_questions=[
            "帮我出一份上个月智算中心运营报告",
            "汇总 2026-10 的算力收入、任务类型占比和严重告警",
        ],
    ),
    "router": AgentInfo(
        key="router",
        name="智算云内部业务服务台",
        architecture="router_skill",
        description=(
            "面向平台员工，先判断是查算力任务、账单结算还是设备告警，再路由到对应 Skill。"
            "每个 Skill 有独立工具、提示词和知识范围。"
        ),
        roles=["admin", "operator", "scheduler", "customer"],
        tools=sorted(
            set().union(
                TOOL_ALLOWLISTS["job_ops"],
                TOOL_ALLOWLISTS["billing"],
                TOOL_ALLOWLISTS["alert_ops"],
            )
        ),
        sample_questions=[
            "JOB20261108000001 排队这么久是什么原因？",
            "算力账单多久结算一次？",
            "现在有哪些严重设备告警？",
        ],
        skills=[
            AgentSkillInfo(
                key="job_ops",
                name="算力作业诊断 Skill",
                description="任务状态、调度队列、资源池余量和作业生命周期",
                tools=sorted(TOOL_ALLOWLISTS["job_ops"]),
                knowledge_scope="04_设备与资源池、05_任务调度",
            ),
            AgentSkillInfo(
                key="billing",
                name="账单服务 Skill",
                description="算力订单、账单、钱包、预付和结算规则",
                tools=sorted(TOOL_ALLOWLISTS["billing"]),
                knowledge_scope="06_计费套餐与钱包结算",
            ),
            AgentSkillInfo(
                key="alert_ops",
                name="告警分诊 Skill",
                description="设备过温、负载、宕机、网络告警与报障处置",
                tools=sorted(TOOL_ALLOWLISTS["alert_ops"]),
                knowledge_scope="07_告警分诊、08_能效看板",
            ),
        ],
    ),
}


def available_agents(role: str) -> list[AgentInfo]:
    return [item for item in AGENTS.values() if role in item.roles]


def tool_names() -> list[str]:
    return sorted(TOOL_SPECS)
