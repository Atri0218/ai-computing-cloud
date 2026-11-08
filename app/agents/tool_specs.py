"""工具 Schema、白名单与 Skill 知识范围。"""

from __future__ import annotations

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


class DifyReportArgs(AppBaseModel):
    facts: dict[str, object] = Field(description="已经由真实业务工具取得的月报事实")
    focus: str = Field(default="运营概况与异常说明", max_length=200)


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
    "get_alert_summary": ToolSpec(
        name="get_alert_summary",
        description="查询指定自然月的真实告警数量、级别分布和未闭环告警。",
        args_model=AlertSummaryArgs,
        source="mcp",
        timeout_seconds=settings.agent_tool_timeout_seconds,
    ),
    "run_dify_report_workflow": ToolSpec(
        name="run_dify_report_workflow",
        description="把前面取得的真实月报事实送入固定 Dify 工作流生成叙述。不得伪造输入。",
        args_model=DifyReportArgs,
        source="local",
        timeout_seconds=settings.dify_timeout_seconds,
    ),
}


TOOL_ALLOWLISTS: dict[str, frozenset[str]] = {
    "service": frozenset({"search_knowledge", "get_job_status", "get_pool_status"}),
    "report": frozenset(
        {
            "search_knowledge",
            "get_billing_summary",
            "get_job_type_breakdown",
            "get_alert_summary",
            "run_dify_report_workflow",
        }
    ),
    "job_ops": frozenset({"search_knowledge", "get_job_status", "get_pool_status"}),
    "billing": frozenset(
        {
            "search_knowledge",
            "get_billing_summary",
            "get_job_billing",
            "run_dify_report_workflow",
        }
    ),
    "alert_ops": frozenset({"search_knowledge", "get_alert_summary"}),
}


KNOWLEDGE_SCOPES: dict[str, tuple[str, ...]] = {
    "service": ("04_", "05_"),
    "report": ("05_", "06_", "07_", "08_"),
    "job_ops": ("04_", "05_"),
    "billing": ("06_",),
    "alert_ops": ("07_", "08_"),
}


def tool_schemas(allowlist: frozenset[str]) -> list[dict[str, object]]:
    return [TOOL_SPECS[name].openai_schema() for name in sorted(allowlist)]
