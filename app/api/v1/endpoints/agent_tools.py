"""MCP Server 使用的业务工具后端接口。

这些接口不直接展示给前端。MCP Server 携带终端用户的 Bearer Token 调用它们，因此
RBAC 与 ``customer_scope`` 仍然生效；MCP 工具参数里没有可伪造的 customer_id。
``action-proposals`` 只创建待确认处置单，真实写操作必须另行调用确认接口。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, Query

from app.api.deps import (
    AgentActionServiceDep,
    AgentToolServiceDep,
    CurrentUser,
    require_permissions,
)
from app.core.response import UnifiedApiRoute
from app.schemas.agent import AgentActionOut, AgentActionProposalIn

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


@router.get("/capacity/forecast", summary="基于历史订单预测资源池容量需求（MCP）")
async def capacity_forecast(
    service: AgentToolServiceDep,
    user: CurrentUser,
    pool_id: int = Query(ge=1),
    history_days: int = Query(default=30, ge=7, le=90),
    horizon_days: int = Query(default=7, ge=1, le=30),
) -> dict[str, Any]:
    return await service.capacity_forecast(
        user,
        pool_id=pool_id,
        history_days=history_days,
        horizon_days=horizon_days,
    )


@router.get("/energy/summary", summary="查询全数据中心能效摘要（MCP）")
async def energy_summary(
    service: AgentToolServiceDep,
    user: CurrentUser,
    days: int = Query(default=30, ge=7, le=90),
) -> dict[str, Any]:
    return await service.energy_summary(user, days=days)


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


@router.get("/alert-reports", summary="查询真实报障工单（MCP）")
async def alert_reports(
    service: AgentToolServiceDep,
    user: CurrentUser,
    status: str | None = Query(default=None, pattern=r"^(pending|triaged|rejected)$"),
    limit: int = Query(default=10, ge=1, le=20),
) -> dict[str, Any]:
    return await service.alert_reports(user, status=status, limit=limit)


@router.get("/alerts", summary="查询真实告警列表（MCP）")
async def alerts(
    service: AgentToolServiceDep,
    user: CurrentUser,
    status: str | None = Query(default=None, pattern=r"^(open|resolved)$"),
    level: str | None = Query(default=None, pattern=r"^(info|warning|critical)$"),
    limit: int = Query(default=10, ge=1, le=20),
) -> dict[str, Any]:
    return await service.alerts(user, status=status, level=level, limit=limit)


@router.get("/alerts/detail", summary="按 ID 查询真实告警（MCP）")
async def alert_detail(
    service: AgentToolServiceDep,
    user: CurrentUser,
    alert_id: int = Query(ge=1),
) -> dict[str, Any]:
    return await service.alert_detail(user, alert_id)


@router.get("/devices/detail", summary="按设备编码查询真实设备（MCP）")
async def device_detail(
    service: AgentToolServiceDep,
    user: CurrentUser,
    device_code: str = Query(min_length=2, max_length=64),
) -> dict[str, Any]:
    return await service.device_detail(user, device_code)


@router.get("/alert-reports/demo-diagnosis", summary="生成演示分诊诊断（MCP）")
async def diagnose_report_demo(
    service: AgentToolServiceDep,
    user: CurrentUser,
    job_no: str = Query(min_length=4, max_length=64),
) -> dict[str, Any]:
    return await service.diagnose_report_demo(user, job_no)


@router.post("/action-proposals", summary="创建待确认 Agent 处置单（MCP）")
async def create_action_proposal(
    payload: AgentActionProposalIn,
    service: AgentActionServiceDep,
    user: CurrentUser,
    agent_scope: str = Header(alias="X-Agent-Scope"),
    trace_id: str | None = Header(default=None, alias="X-Trace-ID"),
) -> AgentActionOut:
    return await service.propose(
        payload,
        user=user,
        scope=agent_scope,
        trace_id=trace_id,
    )
