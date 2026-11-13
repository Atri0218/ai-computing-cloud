"""三个业务 Agent 与 Router Skill 的静态注册表。"""

from __future__ import annotations

from app.agents.tool_specs import TOOL_ALLOWLISTS, TOOL_SPECS
from app.schemas.agent import AgentInfo, AgentSkillInfo

AGENTS: dict[str, AgentInfo] = {
    "job": AgentInfo(
        key="job",
        name="算力任务处置助手",
        architecture="react",
        description=(
            "诊断算力任务排队、运行异常和失败原因；查询任务、资源池和调度规则后，"
            "生成取消任务或调整排队优先级的待确认处置单，确认后执行并验证。"
        ),
        roles=["admin", "operator", "scheduler", "customer"],
        tools=sorted(TOOL_ALLOWLISTS["job"]),
        sample_questions=[
            "我的 GPU 训练任务 JOB20261028134F4F 当前状态和资源池余量如何？",
            "查询 JOB20261028134F4F 的资源池余量，如果符合规则就取消任务",
            "把任务 JOB20261028134F4F 暂停排队，并保留在真实调度队列中",
            "恢复我暂停排队的任务 JOB20261028134F4F",
        ],
    ),
    "alert": AgentInfo(
        key="alert",
        name="告警闭环助手",
        architecture="plan_execute",
        description=(
            "使用 LangGraph 对真实报障和告警执行检查、规则检索、分诊决策和闭环提议；"
            "人工确认后驳回报障、转正式告警或关闭告警，并重新查询验证。"
        ),
        roles=["admin", "operator"],
        tools=sorted(TOOL_ALLOWLISTS["alert"]),
        sample_questions=[
            (
                "查看任务 JOB20261109C95BB1 的待分诊报障。请结合规则诊断设备告警类型、"
                "异常原因、告警级别、认定设备和分诊说明，并创建待确认转告警处置单。"
            ),
            (
                "将待分诊报障 6 转为正式告警：运维人工认定设备 GPU-A02，"
                "类型 load，级别 warning，说明为“任务输出全零，需要排查 GPU-A02”。"
                "请先核对真实设备和规则，再创建待确认处置单。"
            ),
            (
                "针对未闭环告警 14，我已确认完成网络和节点检查，可以关闭。"
                "请先核对真实告警状态和处置规则，再创建待确认关闭处置单。"
            ),
        ],
    ),
    "operations": AgentInfo(
        key="operations",
        name="智算云运营协同助手",
        architecture="router_skill",
        description=(
            "面向运营人员，先判断是容量扩容、账单对账还是绿色算力优化，再进入独立 Skill；"
            "每个 Skill 使用自己的工具和知识库，创建可查询、可下载的待确认处置单。"
        ),
        roles=["admin", "operator"],
        tools=sorted(
            set().union(
                TOOL_ALLOWLISTS["capacity_action"],
                TOOL_ALLOWLISTS["reconciliation"],
                TOOL_ALLOWLISTS["green_optimization"],
            )
        ),
        sample_questions=[
            (
                "根据资源池 14 最近 30 天的订单，预测未来 7 天 GPU 峰值需求；"
                "如果预计容量不足，按规则创建待确认扩容申请。"
            ),
            (
                "根据资源池 15 最近 30 天的订单，预测未来 7 天 GPU 峰值需求；"
                "如果容量充足，不要创建扩容申请。"
            ),
            "JOB20261108000001 的账单可能有问题，帮我创建对账异常单",
            "分析当前资源池利用率和最近 30 天 PUE，生成一份可下载的绿色算力优化建议书。",
        ],
        skills=[
            AgentSkillInfo(
                key="capacity_action",
                name="容量扩容 Skill",
                description="资源池余量评估、扩容规则检索和扩容申请处置单",
                tools=sorted(TOOL_ALLOWLISTS["capacity_action"]),
                knowledge_scope="04_设备与资源池、05_任务调度、08_能效看板",
            ),
            AgentSkillInfo(
                key="reconciliation",
                name="账单对账 Skill",
                description="任务与订单核对、计费规则检索和对账异常单",
                tools=sorted(TOOL_ALLOWLISTS["reconciliation"]),
                knowledge_scope="06_计费套餐与钱包结算",
            ),
            AgentSkillInfo(
                key="green_optimization",
                name="绿色算力优化 Skill",
                description="资源池利用率、PUE 与能耗分析，生成可下载的优化建议书",
                tools=sorted(TOOL_ALLOWLISTS["green_optimization"]),
                knowledge_scope="04_设备与资源池、05_任务调度、08_能效看板",
            ),
        ],
    ),
}


def available_agents(role: str) -> list[AgentInfo]:
    return [item for item in AGENTS.values() if role in item.roles]


def tool_names() -> list[str]:
    return sorted(TOOL_SPECS)
