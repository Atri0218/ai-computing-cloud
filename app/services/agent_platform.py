"""模型服务管理与 Agent 编排配置。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from app.agents.alert_agent import ALERT_SUMMARY_PROMPT
from app.agents.catalog import AGENTS
from app.agents.react_engine import JOB_ACTION_PROMPT
from app.agents.router_agent import ROUTER_BUSINESS_PROMPT
from app.core.config import settings
from app.db.uow import UnitOfWork
from app.exceptions import ConflictError, NotFoundError, ServiceUnavailableError
from app.models.agent_config import AgentConfig
from app.models.model_service import ModelService
from app.models.user import User
from app.schemas.agent import (
    AgentConfigOut,
    AgentConfigUpdateIn,
    AgentFlowStep,
    ModelServiceCreateIn,
    ModelServiceOut,
    ModelServiceTestOut,
    ModelServiceUpdateIn,
)
from app.services.kb_llm import LlmClient
from app.services.secret_box import decrypt_api_key, encrypt_api_key

FLOWS: dict[str, list[AgentFlowStep]] = {
    "job": [
        AgentFlowStep(key="receive", label="接收任务", description="读取任务问题和用户权限"),
        AgentFlowStep(
            key="react",
            label="模型工具循环",
            description="模型依次选择任务、资源池、RAG 和动作提议工具，最多 5 次",
        ),
        AgentFlowStep(
            key="confirm",
            label="人工确认",
            description="用户确认处置单后才取消任务或调整优先级",
        ),
        AgentFlowStep(
            key="verify",
            label="执行验证",
            description="重新查询任务状态并写入审计记录",
        ),
    ],
    "alert": [
        AgentFlowStep(key="plan", label="LangGraph Planner", description="模型选择告警检查路径"),
        AgentFlowStep(key="inspect", label="Inspect", description="执行真实报障、告警和设备查询"),
        AgentFlowStep(key="assess", label="Assess", description="结合 RAG 选择闭环动作或追问"),
        AgentFlowStep(key="propose", label="Propose", description="LangGraph 创建待确认处置单"),
        AgentFlowStep(
            key="confirm",
            label="人工确认",
            description="确认后执行驳回、分诊或告警闭环",
        ),
        AgentFlowStep(key="verify", label="Verify", description="重新查询工单状态验证结果"),
    ],
    "operations": [
        AgentFlowStep(key="receive", label="接收目标", description="读取运营人员业务目标"),
        AgentFlowStep(
            key="router",
            label="意图路由",
            description="模型选择容量扩容、账单对账或绿色算力优化 Skill",
        ),
        AgentFlowStep(
            key="skill",
            label="Skill 执行",
            description="按独立工具白名单和知识范围查询真实事实",
        ),
        AgentFlowStep(
            key="propose",
            label="生成处置单",
            description="模型生成可查询的待确认业务处置单",
        ),
        AgentFlowStep(
            key="confirm",
            label="确认归档",
            description="用户确认后提交扩容、对账或资源优化建议书",
        ),
    ],
}


DEFAULT_AGENT_CONFIGS: dict[str, dict[str, Any]] = {
    "job": {
        "name": "算力任务处置助手",
        "system_prompt": JOB_ACTION_PROMPT,
        "prompt_version": 2,
        "temperature": Decimal("0.10"),
        "knowledge_enabled": True,
    },
    "alert": {
        "name": "告警闭环助手",
        "system_prompt": ALERT_SUMMARY_PROMPT,
        "prompt_version": 1,
        "temperature": Decimal("0.10"),
        "knowledge_enabled": True,
    },
    "operations": {
        "name": "智算云运营协同助手",
        "system_prompt": ROUTER_BUSINESS_PROMPT,
        "prompt_version": 1,
        "temperature": Decimal("0.10"),
        "knowledge_enabled": True,
    },
}


def to_model_out(model: ModelService) -> ModelServiceOut:
    return ModelServiceOut(
        id=model.id,
        code=model.code,
        provider_name=model.provider_name,
        model_name=model.model_name,
        base_url=model.base_url,
        key_configured=bool(model.api_key_cipher),
        is_default=model.is_default,
        enabled=model.enabled,
        last_test_status=model.last_test_status,
        last_test_message=model.last_test_message,
        last_test_at=model.last_test_at,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


class AgentPlatformService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    # ------------------------------ 模型服务 ------------------------------
    async def list_models(self) -> list[ModelServiceOut]:
        rows = await self._uow.model_services.list_services()
        return [to_model_out(row) for row in rows]

    async def create_model(self, payload: ModelServiceCreateIn, *, user: User) -> ModelServiceOut:
        if await self._uow.model_services.get_by_code(payload.code):
            raise ConflictError(f"模型服务编码 {payload.code} 已存在")
        existing = await self._uow.model_services.list_services()
        make_default = payload.is_default or not existing
        if make_default:
            await self._uow.model_services.clear_default()
        model = await self._uow.model_services.add(
            ModelService(
                code=payload.code,
                provider_name=payload.provider_name,
                model_name=payload.model_name,
                base_url=payload.base_url,
                api_key_cipher=encrypt_api_key(payload.api_key),
                is_default=make_default,
                enabled=payload.enabled,
                last_test_status="untested",
                created_by=user.id,
            )
        )
        await self._uow.commit()
        return to_model_out(model)

    async def update_model(
        self,
        model_id: int,
        payload: ModelServiceUpdateIn,
    ) -> ModelServiceOut:
        model = await self._uow.model_services.get_or_raise(model_id, "模型服务")
        changes = payload.model_dump(exclude_unset=True)
        if "api_key" in changes:
            api_key = changes.pop("api_key")
            if api_key:
                model.api_key_cipher = encrypt_api_key(api_key)
        for field, value in changes.items():
            if value is not None:
                setattr(model, field, value)
        model.updated_at = datetime.now()
        await self._uow.commit()
        return to_model_out(model)

    async def set_default(self, model_id: int) -> ModelServiceOut:
        model = await self._uow.model_services.get_or_raise(model_id, "模型服务")
        if not model.enabled:
            raise ConflictError("停用的模型服务不能设为默认")
        await self._uow.model_services.clear_default()
        model.is_default = True
        model.updated_at = datetime.now()
        await self._uow.commit()
        return to_model_out(model)

    async def delete_model(self, model_id: int) -> None:
        model = await self._uow.model_services.get_or_raise(model_id, "模型服务")
        await self._uow.model_services.delete(model)
        await self._uow.commit()

    async def test_model(self, model_id: int) -> ModelServiceTestOut:
        model = await self._uow.model_services.get_or_raise(model_id, "模型服务")
        try:
            client = LlmClient(
                base_url=model.base_url,
                model=model.model_name,
                api_key=decrypt_api_key(model.api_key_cipher),
                temperature=0,
                max_tokens=16,
                timeout=30,
            )
            reply = await client.chat(
                [
                    {
                        "role": "system",
                        "content": "这是连通性测试。只回复 OK，不回答其他内容。",
                    },
                    {"role": "user", "content": "ping"},
                ]
            )
            success = bool(reply.strip())
            message = f"连通成功：{reply.strip()[:120]}" if success else "模型返回空内容"
        except Exception as exc:  # noqa: BLE001 外部服务错误必须落成可见测试状态
            success = False
            message = f"连通失败：{exc}"
        model.last_test_status = "success" if success else "failed"
        model.last_test_message = message[:512]
        model.last_test_at = datetime.now()
        await self._uow.commit()
        return ModelServiceTestOut(
            success=success,
            status=model.last_test_status,
            message=message,
        )

    async def import_qwen_from_env(self, *, user: User) -> ModelServiceOut:
        existing = await self._uow.model_services.get_by_code("qwen-env")
        if existing is not None:
            return to_model_out(existing)
        if not settings.dashscope_api_key:
            raise ServiceUnavailableError("系统环境变量未配置 DASHSCOPE_API_KEY")
        current = await self._uow.model_services.list_services()
        model = await self._uow.model_services.add(
            ModelService(
                code="qwen-env",
                provider_name="通义千问",
                model_name=settings.llm_model,
                base_url=settings.dashscope_base_url,
                api_key_cipher=encrypt_api_key(settings.dashscope_api_key),
                is_default=not current,
                enabled=True,
                last_test_status="untested",
                created_by=user.id,
            )
        )
        await self._uow.commit()
        return to_model_out(model)

    # ------------------------------ Agent 编排 ------------------------------
    async def list_configs(self) -> list[AgentConfigOut]:
        await self._ensure_agent_configs()
        models = {item.id: item for item in await self._uow.model_services.list_services()}
        rows = [await self._uow.agent_configs.get_by_key(key) for key in AGENTS]
        return [self._to_config_out(row, models) for row in rows if row is not None]

    async def update_config(
        self,
        agent_key: str,
        payload: AgentConfigUpdateIn,
        *,
        user: User,
    ) -> AgentConfigOut:
        if agent_key not in AGENTS:
            raise NotFoundError("Agent 编排配置")
        await self._ensure_agent_configs()
        config = await self._uow.agent_configs.get_by_key(agent_key)
        if config is None:
            raise NotFoundError("Agent 编排配置")
        if payload.model_service_id is not None:
            model = await self._uow.model_services.get(payload.model_service_id)
            if model is None or not model.enabled:
                raise ConflictError("选择的模型服务不存在或已停用")
        config.name = payload.name
        config.system_prompt = payload.system_prompt
        config.temperature = payload.temperature
        config.knowledge_enabled = payload.knowledge_enabled
        config.model_service_id = payload.model_service_id
        config.enabled = payload.enabled
        config.updated_by = user.id
        config.updated_at = datetime.now()
        await self._uow.commit()
        models = {item.id: item for item in await self._uow.model_services.list_services()}
        return self._to_config_out(config, models)

    async def runtime_config(
        self,
        agent_key: str,
    ) -> tuple[LlmClient, AgentConfig, bool]:
        """返回实际运行所用 LLM、编排配置和 RAG 开关。"""
        await self._ensure_agent_configs()
        config = await self._uow.agent_configs.get_by_key(agent_key)
        if config is None or not config.enabled:
            raise NotFoundError("启用的 Agent 编排配置")
        model: ModelService | None = None
        if config.model_service_id is not None:
            model = await self._uow.model_services.get(config.model_service_id)
        if model is None:
            model = await self._uow.model_services.get_default()
        if model is None or not model.enabled:
            raise ServiceUnavailableError(
                "没有可用的模型服务。请在「智能体平台 > 模型服务管理」中配置并设为默认"
            )
        llm = LlmClient(
            base_url=model.base_url,
            model=model.model_name,
            api_key=decrypt_api_key(model.api_key_cipher),
            temperature=float(config.temperature),
        )
        return llm, config, config.knowledge_enabled

    async def _ensure_agent_configs(self) -> None:
        changed = False
        for agent_key, values in DEFAULT_AGENT_CONFIGS.items():
            if await self._uow.agent_configs.get_by_key(agent_key) is None:
                await self._uow.agent_configs.add(
                    AgentConfig(
                        agent_key=agent_key,
                        name=values["name"],
                        system_prompt=values["system_prompt"],
                        prompt_version=values["prompt_version"],
                        temperature=values["temperature"],
                        knowledge_enabled=values["knowledge_enabled"],
                        enabled=True,
                    )
                )
                changed = True
            else:
                config = await self._uow.agent_configs.get_by_key(agent_key)
                if config is not None and config.prompt_version < values["prompt_version"]:
                    config.system_prompt = values["system_prompt"]
                    config.prompt_version = values["prompt_version"]
                    changed = True
        if changed:
            await self._uow.commit()

    @staticmethod
    def _to_config_out(
        config: AgentConfig,
        models: dict[int, ModelService],
    ) -> AgentConfigOut:
        model = models.get(config.model_service_id) if config.model_service_id else None
        info = AGENTS[config.agent_key]
        return AgentConfigOut(
            agent_key=config.agent_key,
            architecture=info.architecture,
            name=config.name,
            system_prompt=config.system_prompt,
            temperature=config.temperature,
            knowledge_enabled=config.knowledge_enabled,
            model_service_id=config.model_service_id,
            model_service_name=model.provider_name if model else None,
            enabled=config.enabled,
            flow=FLOWS[config.agent_key],
            updated_at=config.updated_at,
        )
