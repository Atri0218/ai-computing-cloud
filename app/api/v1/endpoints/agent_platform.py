"""模型服务管理与 Agent 编排 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import AgentPlatformServiceDep, CurrentUser, require_permissions
from app.core.response import UnifiedApiRoute
from app.schemas.agent import (
    AgentConfigOut,
    AgentConfigUpdateIn,
    ModelServiceCreateIn,
    ModelServiceOut,
    ModelServiceTestOut,
    ModelServiceUpdateIn,
)

router = APIRouter(
    prefix="/agent-platform",
    tags=["智能体平台管理"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("system:user:manage"))],
)


@router.get("/model-services", response_model=list[ModelServiceOut], summary="模型服务列表")
async def list_model_services(service: AgentPlatformServiceDep) -> list[ModelServiceOut]:
    return await service.list_models()


@router.post(
    "/model-services/from-env",
    response_model=ModelServiceOut,
    summary="从服务器环境变量导入通义模型服务",
)
async def import_qwen_service(
    service: AgentPlatformServiceDep,
    user: CurrentUser,
) -> ModelServiceOut:
    return await service.import_qwen_from_env(user=user)


@router.post("/model-services", response_model=ModelServiceOut, summary="新增模型服务")
async def create_model_service(
    payload: ModelServiceCreateIn,
    service: AgentPlatformServiceDep,
    user: CurrentUser,
) -> ModelServiceOut:
    return await service.create_model(payload, user=user)


@router.patch(
    "/model-services/{model_id}",
    response_model=ModelServiceOut,
    summary="修改模型服务",
)
async def update_model_service(
    model_id: int,
    payload: ModelServiceUpdateIn,
    service: AgentPlatformServiceDep,
) -> ModelServiceOut:
    return await service.update_model(model_id, payload)


@router.post(
    "/model-services/{model_id}/test",
    response_model=ModelServiceTestOut,
    summary="测试模型服务",
)
async def test_model_service(
    model_id: int,
    service: AgentPlatformServiceDep,
) -> ModelServiceTestOut:
    return await service.test_model(model_id)


@router.post(
    "/model-services/{model_id}/default",
    response_model=ModelServiceOut,
    summary="设为默认模型",
)
async def set_default_model(
    model_id: int,
    service: AgentPlatformServiceDep,
) -> ModelServiceOut:
    return await service.set_default(model_id)


@router.delete("/model-services/{model_id}", status_code=204, summary="删除模型服务")
async def delete_model_service(model_id: int, service: AgentPlatformServiceDep) -> None:
    await service.delete_model(model_id)


@router.get("/agent-configs", response_model=list[AgentConfigOut], summary="Agent 编排配置")
async def list_agent_configs(service: AgentPlatformServiceDep) -> list[AgentConfigOut]:
    return await service.list_configs()


@router.put(
    "/agent-configs/{agent_key}",
    response_model=AgentConfigOut,
    summary="保存 Agent 编排配置",
)
async def update_agent_config(
    agent_key: str,
    payload: AgentConfigUpdateIn,
    service: AgentPlatformServiceDep,
    user: CurrentUser,
) -> AgentConfigOut:
    return await service.update_config(agent_key, payload, user=user)
