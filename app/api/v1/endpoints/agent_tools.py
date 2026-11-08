"""MCP Server 使用的只读业务工具后端接口。

这些接口不直接展示给前端。MCP Server 携带终端用户的 Bearer Token 调用它们，因此
RBAC 与 ``customer_scope`` 仍然生效；MCP 工具参数里没有可伪造的 customer_id。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from app.api.deps import AgentToolServiceDep, CurrentUser, require_permissions
from app.core.response import UnifiedApiRoute

router = APIRouter(
    prefix="/agent-tools",
    tags=["Agent 业务工具"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("chat:use"))],
)


@router.get("/jobs/status", summary="按任务编号查询任务（MCP）")
async def job_status(
    service: AgentToolServiceDep,
    user: CurrentUser,
    job_no: str = Query(min_length=4, max_length=64),
) -> dict[str, Any]:
    return await service.job_status(user, job_no)


@router.get("/billing/summary", summary="月度账单汇总（MCP）")
async def billing_summary(
    service: AgentToolServiceDep,
    user: CurrentUser,
    month: str = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
) -> dict[str, Any]:
    return await service.billing_summary(user, month)


@router.get("/jobs/billing", summary="按任务号查询关联账单（MCP）")
async def job_billing(
    service: AgentToolServiceDep,
    user: CurrentUser,
    job_no: str = Query(min_length=4, max_length=64),
) -> dict[str, Any]:
    return await service.job_billing(user, job_no)


@router.get("/jobs/type-breakdown", summary="月度任务类型分布（MCP）")
async def job_type_breakdown(
    service: AgentToolServiceDep,
    user: CurrentUser,
    month: str = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
) -> dict[str, Any]:
    return await service.job_type_breakdown(user, month)


@router.get("/pools/status", summary="资源池余量与状态（MCP）")
async def pool_status(
    service: AgentToolServiceDep,
    pool_code: str | None = Query(default=None, min_length=2, max_length=64),
    pool_id: int | None = Query(default=None, ge=1),
) -> dict[str, Any]:
    return await service.pool_status(pool_code, pool_id)


@router.get(
    "/alerts/summary",
    summary="月度告警汇总（MCP）",
    dependencies=[Depends(require_permissions("alert:view"))],
)
async def alert_summary(
    service: AgentToolServiceDep,
    user: CurrentUser,
    month: str = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
) -> dict[str, Any]:
    return await service.alert_summary(user, month)
