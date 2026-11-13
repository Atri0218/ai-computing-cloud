"""工具 Schema、白名单与 Skill 知识范围。"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, field_validator

from app.agents.contracts import ToolSpec
from app.core.config import settings
from app.schemas.common import AppBaseModel


class KnowledgeSearchArgs(AppBaseModel):
    query: str = Field(min_length=2, max_length=500, description="独立、具体的知识库检索问句")
    top_k: int | None = Field(default=None, ge=1, le=settings.kb_max_top_k)


class JobStatusArgs(AppBaseModel):
    job_no: str = Field(
        min_length=4,
        max_length=64,
        description="必须由用户明确提供的任务编号；缺失时不得自行猜测",
    )

    @field_validator("job_no")
    @classmethod
    def _normalize_job_no(cls, value: str) -> str:
        normalized = value.strip().upper()
        if any(ch.isspace() for ch in normalized):
            raise ValueError("任务编号不能包含空白")
        if not re.fullmatch(r"JOB[A-Z0-9]{4,60}", normalized):
            raise ValueError("任务编号必须来自真实 JOB 编号，不能使用步骤占位符")
        return normalized


class BillingSummaryArgs(AppBaseModel):
    month: str = Field(
        pattern=r"^\d{4}-(0[1-9]|1[0-2])$",
        description="自然月，格式 YYYY-MM；缺省时由系统使用上月",
    )


class JobBillingArgs(AppBaseModel):
    job_no: str = Field(
        min_length=4,
        max_length=64,
        description="必须由用户明确提供的算力任务编号；缺失时不得猜测",
    )

    @field_validator("job_no")
    @classmethod
    def _normalize_job_no(cls, value: str) -> str:
        normalized = value.strip().upper()
        if any(ch.isspace() for ch in normalized):
            raise ValueError("任务编号不能包含空白")
        if not re.fullmatch(r"JOB[A-Z0-9]{4,60}", normalized):
            raise ValueError("任务编号必须来自真实 JOB 编号，不能使用步骤占位符")
        return normalized


class JobTypeBreakdownArgs(AppBaseModel):
    month: str = Field(
        pattern=r"^\d{4}-(0[1-9]|1[0-2])$",
        description="自然月，格式 YYYY-MM",
    )


class AlertSummaryArgs(AppBaseModel):
    month: str = Field(
        pattern=r"^\d{4}-(0[1-9]|1[0-2])$",
        description="自然月，格式 YYYY-MM",
    )
    level: Literal["info", "warning", "critical"] | None = Field(
        default=None, description="可选告警级别"
    )
    limit: int = Field(default=10, ge=1, le=20)


class PoolStatusArgs(AppBaseModel):
    pool_id: int | None = Field(
        default=None,
        ge=1,
        description="任务状态工具返回的资源池 ID；诊断具体任务时优先传该字段",
    )
    pool_code: str | None = Field(
        default=None,
        min_length=2,
        max_length=64,
        description="可选资源池编码；不传时返回全部资源池",
    )


class CapacityForecastArgs(AppBaseModel):
    pool_id: int = Field(ge=1, description="需要预测容量的真实资源池 ID")
    history_days: int = Field(default=30, ge=7, le=90, description="历史订单分析窗口天数")
    horizon_days: int = Field(default=7, ge=1, le=30, description="未来需求预测天数")


class EnergySummaryArgs(AppBaseModel):
    days: int = Field(default=30, ge=7, le=90, description="能效趋势分析窗口天数")


class DifyReportArgs(AppBaseModel):
    """模型无需重写事实或长提示，focus 由绿色优化 Skill 固定提供。"""


class ListAlertReportsArgs(AppBaseModel):
    status: Literal["pending", "triaged", "rejected"] | None = Field(
        default="pending", description="报障状态；处理待办时传 pending"
    )
    limit: int = Field(default=10, ge=1, le=20)


class ListAlertsArgs(AppBaseModel):
    status: Literal["open", "resolved"] | None = Field(default="open")
    level: Literal["info", "warning", "critical"] | None = None
    limit: int = Field(default=10, ge=1, le=20)


class AlertDetailArgs(AppBaseModel):
    alert_id: int = Field(ge=1, description="来自真实告警列表的 alert_id")


class DeviceDetailArgs(AppBaseModel):
    device_code: str = Field(min_length=2, max_length=64, description="真实设备编码")

    @field_validator("device_code")
    @classmethod
    def _normalize_device_code(cls, value: str) -> str:
        return value.strip().upper()


class ReportDemoDiagnosisArgs(AppBaseModel):
    job_no: str = Field(min_length=4, max_length=64, description="待分诊报障关联的真实任务号")

    @field_validator("job_no")
    @classmethod
    def _normalize_job_no(cls, value: str) -> str:
        return value.strip().upper()


class ActionProposalArgs(AppBaseModel):
    action_type: Literal[
        "job_cancel",
        "job_priority",
        "job_hold",
        "job_resume",
        "job_migrate",
        "alert_report_reject",
        "alert_report_triage",
        "alert_resolve",
        "capacity_request",
        "reconciliation_ticket",
        "resource_optimization",
        "shift_handover",
    ] = Field(description="当前 Skill 允许的动作类型")
    target_ref: str = Field(
        min_length=1,
        max_length=128,
        description="真实目标编号：任务号、报障 ID、告警 ID、资源池 ID 或交接班次",
    )
    summary: str = Field(min_length=2, max_length=255, description="向用户展示的动作摘要")
    reason: str = Field(
        min_length=2,
        max_length=4000,
        description="依据真实工具结果和 RAG 规则给出的业务理由",
    )
    payload: dict[str, object] = Field(
        default_factory=dict, description="动作所需结构化参数；不得包含用户身份"
    )


class OptimizationProposalArgs(AppBaseModel):
    title: str = Field(
        default="绿色算力优化建议书",
        min_length=2,
        max_length=128,
        description="文档标题",
    )
    summary: str = Field(min_length=2, max_length=255, description="优化结论摘要")


TOOL_SPECS: dict[str, ToolSpec] = {
    "search_knowledge": ToolSpec(
        name="search_knowledge",
        description=(
            "检索智算云项目自身知识库。只能用于业务规则、字段口径、操作流程；"
            "实时任务、账单、告警必须调用业务工具。"
        ),
        args_model=KnowledgeSearchArgs,
        source="local",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "get_job_status": ToolSpec(
        name="get_job_status",
        description="按任务编号查询真实任务状态、类型、资源量、时间和客户归属。必须传 job_no。",
        args_model=JobStatusArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "get_billing_summary": ToolSpec(
        name="get_billing_summary",
        description="查询指定自然月的真实账单总额、已付、待付和订单数。",
        args_model=BillingSummaryArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "get_job_billing": ToolSpec(
        name="get_job_billing",
        description="按任务编号查询真实预付订单、金额、支付状态和退款依据。必须传 job_no。",
        args_model=JobBillingArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "get_job_type_breakdown": ToolSpec(
        name="get_job_type_breakdown",
        description="查询指定自然月训练、推理、数据作业的任务数与占比。",
        args_model=JobTypeBreakdownArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "get_pool_status": ToolSpec(
        name="get_pool_status",
        description=(
            "查询资源池真实总容量、已用量和可用 GPU/CPU。"
            "诊断具体任务时应优先传 get_job_status 返回的 pool_id。"
        ),
        args_model=PoolStatusArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "forecast_capacity_demand": ToolSpec(
        name="forecast_capacity_demand",
        description=(
            "基于最近历史订单关联任务的 GPU 数和运行时长，预测资源池未来并发 GPU 峰值。"
            "结果包含趋势、置信度、模拟数据声明和预测依据；模型不得自行心算替代该工具。"
        ),
        args_model=CapacityForecastArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "get_energy_summary": ToolSpec(
        name="get_energy_summary",
        description=(
            "查询全数据中心最近 PUE、能耗和碳排趋势。该指标没有资源池维度，"
            "不能把某个池的利用率直接归因到该池 PUE。"
        ),
        args_model=EnergySummaryArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "get_alert_summary": ToolSpec(
        name="get_alert_summary",
        description="查询指定自然月的真实告警数量、级别分布和未闭环告警。",
        args_model=AlertSummaryArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "run_dify_report_workflow": ToolSpec(
        name="run_dify_report_workflow",
        description=(
            "把本次运行中前面取得的真实业务观测自动送入固定 Dify 工作流生成叙述。"
            "模型只提供 focus，不需要重写完整 facts。"
        ),
        args_model=DifyReportArgs,
        source="local",
        timeout_seconds=settings.dify_timeout_seconds,
    ),
    "list_alert_reports": ToolSpec(
        name="list_alert_reports",
        description="查询真实报障工单列表；分诊前必须使用真实 report_id。",
        args_model=ListAlertReportsArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "list_alerts": ToolSpec(
        name="list_alerts",
        description="查询真实设备告警列表；关闭告警前必须核对真实 alert_id 和 open 状态。",
        args_model=ListAlertsArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "get_alert": ToolSpec(
        name="get_alert",
        description="按真实告警 ID 查询当前状态、设备、级别和处置人。",
        args_model=AlertDetailArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "get_device": ToolSpec(
        name="get_device",
        description="按设备编码查询真实设备 ID，用于报障分诊，不允许猜测设备。",
        args_model=DeviceDetailArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "diagnose_alert_report_demo": ToolSpec(
        name="diagnose_alert_report_demo",
        description=(
            "课程演示模式：根据真实报障内容生成候选设备、告警类型、级别和分诊说明。"
            "返回 simulation=true 和免责声明，绝不能冒充实时监控结论。"
        ),
        args_model=ReportDemoDiagnosisArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "create_action_proposal": ToolSpec(
        name="create_action_proposal",
        description=(
            "创建待人工确认的业务处置单，不会直接修改任务或告警。"
            "支持取消、优先级、暂停/恢复调度、告警闭环和运营单据；"
            "模型必须先生成真实目标参数并说明依据，用户确认后系统才执行。"
        ),
        args_model=ActionProposalArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "create_optimization_proposal": ToolSpec(
        name="create_optimization_proposal",
        description=(
            "把真实资源池利用率、能效数据和本轮 Dify 叙述合成为 Markdown 优化建议书，"
            "创建待人工确认的资源优化处置单。"
        ),
        args_model=OptimizationProposalArgs,
        source="local",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
}


TOOL_ALLOWLISTS: dict[str, frozenset[str]] = {
    "job": frozenset(
        {
            "search_knowledge",
            "get_job_status",
            "get_pool_status",
            "create_action_proposal",
        }
    ),
    "alert": frozenset(
        {
            "search_knowledge",
            "list_alert_reports",
            "list_alerts",
            "get_alert",
            "get_device",
            "diagnose_alert_report_demo",
            "get_job_status",
            "create_action_proposal",
        }
    ),
    "capacity_action": frozenset(
        {
            "search_knowledge",
            "forecast_capacity_demand",
            "get_pool_status",
            "create_action_proposal",
        }
    ),
    "reconciliation": frozenset(
        {
            "search_knowledge",
            "get_job_status",
            "get_job_billing",
            "create_action_proposal",
        }
    ),
    "green_optimization": frozenset(
        {
            "search_knowledge",
            "get_pool_status",
            "get_energy_summary",
            "run_dify_report_workflow",
            "create_optimization_proposal",
        }
    ),
}


KNOWLEDGE_SCOPES: dict[str, tuple[str, ...]] = {
    "job": ("04_", "算力设备与资源池", "05_", "任务调度与作业生命周期"),
    "alert": ("07_", "运行告警与报障分诊", "08_", "绿色能效与运营看板"),
    "capacity_action": (
        "04_",
        "算力设备与资源池",
        "05_",
        "任务调度与作业生命周期",
        "08_",
        "绿色能效与运营看板",
    ),
    "reconciliation": ("06_", "计费套餐与钱包结算"),
    "green_optimization": (
        "04_",
        "算力设备与资源池",
        "08_",
        "绿色能效与运营看板",
        "05_",
        "任务调度与作业生命周期",
    ),
}


def tool_schemas(allowlist: frozenset[str]) -> list[dict[str, object]]:
    return [TOOL_SPECS[name].openai_schema() for name in sorted(allowlist)]
