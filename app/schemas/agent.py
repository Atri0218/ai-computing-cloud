"""Agent 接口 Schema。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import Field, field_validator

from app.core.config import settings
from app.schemas.chat import ChatCitation
from app.schemas.common import AppBaseModel, ORMModel


class AgentSkillInfo(AppBaseModel):
    key: str
    name: str
    description: str
    tools: list[str]
    knowledge_scope: str


class AgentInfo(AppBaseModel):
    key: str
    name: str
    architecture: Literal["react", "plan_execute", "router_skill"]
    description: str
    roles: list[str]
    tools: list[str]
    sample_questions: list[str]
    skills: list[AgentSkillInfo] = Field(default_factory=list)


class AgentRunIn(AppBaseModel):
    question: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(
        default=settings.kb_top_k,
        ge=1,
        le=settings.kb_max_top_k,
        description="RAG 工具最多取回的资料片段数",
    )
    skill_hint: str | None = Field(
        default=None,
        max_length=32,
        description="仅 Router Agent 使用的可选提示；实际路由仍由模型判断",
    )


class AgentStepOut(ORMModel):
    id: int
    seq: int
    kind: str
    node: str | None = None
    tool_name: str | None = None
    arguments: dict[str, Any] | None = None
    result: dict[str, Any] | list[Any] | str | None = None
    success: bool | None = None
    elapsed_ms: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    detail: str | None = None
    created_at: datetime


class AgentRunOut(ORMModel):
    id: int
    agent_key: str
    architecture: str
    question: str
    status: str
    route_skill: str | None = None
    plan: list[dict[str, Any]] | None = None
    final_answer: str | None = None
    citations: list[ChatCitation] | None = None
    trace_id: str | None = None
    tool_call_count: int = 0
    replan_count: int = 0
    stop_reason: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: datetime
    finished_at: datetime | None = None
    created_at: datetime
    steps: list[AgentStepOut] = Field(default_factory=list)


class AgentRunPage(AppBaseModel):
    items: list[AgentRunOut]
    total: int
    page: int
    page_size: int


AgentActionType = Literal[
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
]


class AgentActionProposalIn(AppBaseModel):
    """模型生成的动作草案；只创建待确认记录，不直接执行业务修改。"""

    action_type: AgentActionType
    target_ref: str = Field(min_length=1, max_length=128)
    summary: str = Field(min_length=2, max_length=255)
    reason: str = Field(min_length=2, max_length=4000)
    payload: dict[str, Any] = Field(default_factory=dict)


class AgentActionConfirmIn(AppBaseModel):
    action_no: str = Field(min_length=8, max_length=64)
    confirm: Literal[True] = Field(description="必须显式确认后才执行真实业务动作")


class AgentActionRejectIn(AppBaseModel):
    action_no: str = Field(min_length=8, max_length=64)


class AgentActionOut(ORMModel):
    id: int
    action_no: str
    agent_key: str
    skill_key: str | None = None
    action_type: str
    target_type: str
    target_id: int | None = None
    target_ref: str
    summary: str
    reason: str
    payload: dict[str, Any]
    status: str
    requested_by: int
    confirmed_by: int | None = None
    trace_id: str | None = None
    confirmation_expires_at: datetime
    confirmed_at: datetime | None = None
    executed_at: datetime | None = None
    result: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None
    error_message: str | None = None
    created_at: datetime


class ModelServiceCreateIn(AppBaseModel):
    code: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    provider_name: str = Field(min_length=2, max_length=64)
    model_name: str = Field(min_length=1, max_length=128)
    base_url: str = Field(min_length=8, max_length=255)
    api_key: str = Field(min_length=1, max_length=512)
    is_default: bool = False
    enabled: bool = True

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        normalized = value.rstrip("/")
        if not normalized.startswith(("https://", "http://")):
            raise ValueError("兼容接口地址必须以 http:// 或 https:// 开头")
        return normalized


class ModelServiceUpdateIn(AppBaseModel):
    provider_name: str | None = Field(default=None, min_length=2, max_length=64)
    model_name: str | None = Field(default=None, min_length=1, max_length=128)
    base_url: str | None = Field(default=None, min_length=8, max_length=255)
    api_key: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.rstrip("/")
        if not normalized.startswith(("https://", "http://")):
            raise ValueError("兼容接口地址必须以 http:// 或 https:// 开头")
        return normalized


class ModelServiceOut(ORMModel):
    id: int
    code: str
    provider_name: str
    model_name: str
    base_url: str
    key_configured: bool
    is_default: bool
    enabled: bool
    last_test_status: str
    last_test_message: str | None = None
    last_test_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ModelServiceTestOut(AppBaseModel):
    success: bool
    status: str
    message: str


class AgentFlowStep(AppBaseModel):
    key: str
    label: str
    description: str
    required: bool = True


class AgentConfigOut(ORMModel):
    agent_key: str
    architecture: str
    name: str
    system_prompt: str
    temperature: Decimal
    knowledge_enabled: bool
    model_service_id: int | None = None
    model_service_name: str | None = None
    enabled: bool
    flow: list[AgentFlowStep]
    updated_at: datetime


class AgentConfigUpdateIn(AppBaseModel):
    name: str = Field(min_length=2, max_length=128)
    system_prompt: str = Field(min_length=10, max_length=8000)
    temperature: Decimal = Field(ge=0, le=1)
    knowledge_enabled: bool
    model_service_id: int | None = Field(default=None, ge=1)
    enabled: bool = True
