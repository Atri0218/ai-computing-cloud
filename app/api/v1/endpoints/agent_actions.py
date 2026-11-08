"""Agent 处置单确认、撤销与查询 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import AgentActionServiceDep, CurrentUser, require_permissions
from app.core.response import UnifiedApiRoute
from app.schemas.agent import (
    AgentActionConfirmIn,
    AgentActionOut,
    AgentActionRejectIn,
)

router = APIRouter(
    prefix="/agent-actions",
    tags=["Agent 业务处置"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("chat:use"))],
)


@router.get("/pending", response_model=list[AgentActionOut], summary="我的待确认 Agent 动作")
async def pending_actions(
    service: AgentActionServiceDep,
    user: CurrentUser,
) -> list[AgentActionOut]:
    return await service.list_pending(user=user)


@router.post(
    "/{action_id}/confirm",
    response_model=AgentActionOut,
    summary="人工确认并执行 Agent 动作",
)
async def confirm_action(
    action_id: int,
    payload: AgentActionConfirmIn,
    service: AgentActionServiceDep,
    user: CurrentUser,
) -> AgentActionOut:
    return await service.confirm(action_id, action_no=payload.action_no, user=user)


@router.post(
    "/{action_id}/reject",
    response_model=AgentActionOut,
    summary="撤销待确认 Agent 动作",
)
async def reject_action(
    action_id: int,
    payload: AgentActionRejectIn,
    service: AgentActionServiceDep,
    user: CurrentUser,
) -> AgentActionOut:
    return await service.reject(action_id, action_no=payload.action_no, user=user)
