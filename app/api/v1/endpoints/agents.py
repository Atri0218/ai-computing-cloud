"""多 Agent API。"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request

from app.api.deps import (
    AccessToken,
    AgentServiceDep,
    CurrentUser,
    PaginationDep,
    require_permissions,
)
from app.core.response import UnifiedApiRoute
from app.schemas.agent import AgentInfo, AgentRunIn, AgentRunOut, AgentRunPage

router = APIRouter(
    prefix="/agents",
    tags=["业务智能体"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("chat:use"))],
)


@router.get("/catalog", response_model=list[AgentInfo], summary="当前角色可用的 Agent")
async def catalog(service: AgentServiceDep, user: CurrentUser) -> list[AgentInfo]:
    return service.list_agents(user)


@router.post("/{agent_key}/runs", response_model=AgentRunOut, summary="执行 Agent")
async def run_agent(
    request: Request,
    agent_key: str,
    payload: AgentRunIn,
    service: AgentServiceDep,
    user: CurrentUser,
    access_token: AccessToken,
) -> AgentRunOut:
    trace_id = uuid.uuid4().hex
    request.state.trace_id = trace_id
    return await service.run(
        agent_key,
        payload,
        user,
        access_token,
        trace_id=trace_id,
    )


@router.get("/runs", response_model=AgentRunPage, summary="我的 Agent 运行记录")
async def list_runs(
    pagination: PaginationDep,
    service: AgentServiceDep,
    user: CurrentUser,
) -> AgentRunPage:
    return await service.list_runs(pagination, user_id=user.id)


@router.get("/runs/{run_id}", response_model=AgentRunOut, summary="运行详情与步骤")
async def get_run(
    run_id: int,
    service: AgentServiceDep,
    user: CurrentUser,
) -> AgentRunOut:
    return await service.get_run(run_id, user_id=user.id)
