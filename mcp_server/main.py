"""独立 MCP Server：向 Agent 暴露真实业务工具。

启动：
    uv run python -m mcp_server.main

Agent 通过 Streamable HTTP 作为 MCP Client 调用。每个请求携带当前用户 Bearer Token，
MCP Server 只做协议适配，实际查询仍进入 FastAPI 后端并复用 RBAC 与数据作用域。
"""

from __future__ import annotations

from typing import Any

import httpx
from app.core.config import settings
from mcp.server.mcpserver import Context, MCPServer

mcp = MCPServer(
    name="ai-computing-cloud-tools",
    title="智算云业务工具",
    description="任务、资源、账单、告警查询，以及待人工确认的 Agent 处置单。",
    version="2.0.0",
    instructions=(
        "业务查询读取真实数据库；create_action_proposal 只创建待确认处置单，"
        "不会直接修改任务或告警。用户身份来自 Authorization header，"
        "工具参数不得包含 customer_id 或 user_id。"
    ),
)


def _request_identity(ctx: Context[Any, Any]) -> tuple[str, dict[str, str]]:
    headers = dict(ctx.headers or {})
    if settings.mcp_shared_key and headers.get("x-mcp-key") != settings.mcp_shared_key:
        raise PermissionError("MCP 客户端密钥无效")
    authorization = headers.get("authorization", "")
    if not authorization.lower().startswith("bearer "):
        raise PermissionError("MCP 请求缺少用户 Bearer Token")
    forward_headers = {"Authorization": authorization}
    for header in ("x-agent-scope", "x-trace-id"):
        if value := headers.get(header):
            forward_headers[header] = value
    return authorization, forward_headers


async def _backend_get(
    ctx: Context[Any, Any],
    path: str,
    *,
    params: dict[str, Any],
) -> dict[str, Any]:
    _, headers = _request_identity(ctx)
    url = f"{settings.mcp_backend_base_url.rstrip('/')}{path}"
    async with httpx.AsyncClient(timeout=settings.agent_tool_timeout_seconds) as client:
        try:
            response = await client.get(url, params=params, headers=headers)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"业务后端不可用：{type(exc).__name__}") from exc
    if response.status_code >= 400:
        detail = response.text[:300]
        business_code: object = None
        try:
            payload = response.json()
            detail = str(payload.get("message") or detail)
            business_code = payload.get("code")
        except ValueError:
            pass
        return {
            "__tool_error__": True,
            "error_code": (
                "not_found" if response.status_code == 404 else f"http_{response.status_code}"
            ),
            "business_code": business_code,
            "message": detail,
        }
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("code") != 0:
        raise RuntimeError("业务后端返回了非成功信封")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("业务工具结果不是对象")
    return data


async def _backend_post(
    ctx: Context[Any, Any],
    path: str,
    *,
    body: dict[str, Any],
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    _, headers = _request_identity(ctx)
    if extra_headers:
        headers.update(extra_headers)
    url = f"{settings.mcp_backend_base_url.rstrip('/')}{path}"
    async with httpx.AsyncClient(timeout=settings.agent_tool_timeout_seconds) as client:
        try:
            response = await client.post(url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"业务后端不可用：{type(exc).__name__}") from exc
    if response.status_code >= 400:
        detail = response.text[:300]
        business_code: object = None
        try:
            payload = response.json()
            detail = str(payload.get("message") or detail)
            business_code = payload.get("code")
        except ValueError:
            pass
        return {
            "__tool_error__": True,
            "error_code": (
                "not_found" if response.status_code == 404 else f"http_{response.status_code}"
            ),
            "business_code": business_code,
            "message": detail,
        }
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("code") != 0:
        raise RuntimeError("业务后端返回了非成功信封")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("业务工具结果不是对象")
    return data


@mcp.tool()
async def get_job_status(job_no: str, ctx: Context[Any, Any]) -> dict[str, Any]:
    """按任务编号查询真实任务状态。job_no 为必填参数，不允许猜测或留空。"""
    return await _backend_get(ctx, "/agent-tools/jobs/status", params={"job_no": job_no})


@mcp.tool()
async def get_billing_summary(month: str, ctx: Context[Any, Any]) -> dict[str, Any]:
    """查询指定 YYYY-MM 月份的真实订单金额、已付、待付和订单数。"""
    return await _backend_get(ctx, "/agent-tools/billing/summary", params={"month": month})


@mcp.tool()
async def get_job_billing(job_no: str, ctx: Context[Any, Any]) -> dict[str, Any]:
    """按任务编号查询关联订单、预付金额和当前支付/退款状态。"""
    return await _backend_get(ctx, "/agent-tools/jobs/billing", params={"job_no": job_no})


@mcp.tool()
async def get_pool_status(
    ctx: Context[Any, Any],
    pool_code: str | None = None,
    pool_id: int | None = None,
) -> dict[str, Any]:
    """查询资源池总容量、已用量和可用资源；优先使用任务返回的 pool_id。"""
    params: dict[str, Any] = {}
    if pool_id is not None:
        params["pool_id"] = pool_id
    elif pool_code:
        params["pool_code"] = pool_code
    return await _backend_get(ctx, "/agent-tools/pools/status", params=params)


@mcp.tool()
async def forecast_capacity_demand(
    pool_id: int,
    ctx: Context[Any, Any],
    history_days: int = 30,
    horizon_days: int = 7,
) -> dict[str, Any]:
    """基于最近订单关联的算力任务预测资源池未来 GPU 峰值需求。"""
    return await _backend_get(
        ctx,
        "/agent-tools/capacity/forecast",
        params={
            "pool_id": pool_id,
            "history_days": history_days,
            "horizon_days": horizon_days,
        },
    )


@mcp.tool()
async def get_energy_summary(ctx: Context[Any, Any], days: int = 30) -> dict[str, Any]:
    """查询全数据中心近期 PUE、能耗和碳排趋势；不能归因到单个资源池。"""
    return await _backend_get(
        ctx,
        "/agent-tools/energy/summary",
        params={"days": days},
    )


@mcp.tool()
async def get_job_type_breakdown(month: str, ctx: Context[Any, Any]) -> dict[str, Any]:
    """查询指定 YYYY-MM 月份训练、推理、数据作业数量及占比。"""
    return await _backend_get(
        ctx,
        "/agent-tools/jobs/type-breakdown",
        params={"month": month},
    )


@mcp.tool()
async def get_alert_summary(month: str, ctx: Context[Any, Any]) -> dict[str, Any]:
    """查询指定 YYYY-MM 月份的真实告警总数、未闭环数和级别分布。"""
    return await _backend_get(ctx, "/agent-tools/alerts/summary", params={"month": month})


@mcp.tool()
async def list_alert_reports(
    ctx: Context[Any, Any],
    status: str | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """查询真实报障工单；运维处理时通常传 status=pending。"""
    params: dict[str, Any] = {"limit": limit}
    if status:
        params["status"] = status
    return await _backend_get(ctx, "/agent-tools/alert-reports", params=params)


@mcp.tool()
async def list_alerts(
    ctx: Context[Any, Any],
    status: str | None = None,
    level: str | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """查询真实设备告警列表，可按 open/resolved 和级别过滤。"""
    params: dict[str, Any] = {"limit": limit}
    if status:
        params["status"] = status
    if level:
        params["level"] = level
    return await _backend_get(ctx, "/agent-tools/alerts", params=params)


@mcp.tool()
async def get_alert(alert_id: int, ctx: Context[Any, Any]) -> dict[str, Any]:
    """按告警 ID 查询真实告警，闭环前必须核对当前状态。"""
    return await _backend_get(
        ctx,
        "/agent-tools/alerts/detail",
        params={"alert_id": alert_id},
    )


@mcp.tool()
async def get_device(device_code: str, ctx: Context[Any, Any]) -> dict[str, Any]:
    """按设备编码查询内部设备 ID、类型和运行状态，供报障分诊使用。"""
    return await _backend_get(
        ctx,
        "/agent-tools/devices/detail",
        params={"device_code": device_code},
    )


@mcp.tool()
async def diagnose_alert_report_demo(job_no: str, ctx: Context[Any, Any]) -> dict[str, Any]:
    """演示模式：根据真实报障生成候选设备、类型、级别和分诊说明，结果明确标记为模拟。"""
    return await _backend_get(
        ctx,
        "/agent-tools/alert-reports/demo-diagnosis",
        params={"job_no": job_no},
    )


@mcp.tool()
async def create_action_proposal(
    action_type: str,
    target_ref: str,
    summary: str,
    reason: str,
    payload: dict[str, Any],
    ctx: Context[Any, Any],
) -> dict[str, Any]:
    """创建待人工确认的业务处置单。此工具不会直接修改任务或告警。"""
    return await _backend_post(
        ctx,
        "/agent-tools/action-proposals",
        body={
            "action_type": action_type,
            "target_ref": target_ref,
            "summary": summary,
            "reason": reason,
            "payload": payload,
        },
    )


def main() -> None:
    mcp.run(
        transport="streamable-http",
        host=settings.mcp_server_host,
        port=settings.mcp_server_port,
        streamable_http_path="/mcp",
    )


if __name__ == "__main__":
    main()
