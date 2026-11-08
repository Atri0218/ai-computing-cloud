"""独立 MCP Server：向 Agent 暴露真实只读业务工具。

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
    description="任务状态、账单汇总、任务类型结构和告警统计的真实只读查询。",
    version="1.0.0",
    instructions=(
        "所有工具只读。任务状态必须传 job_no；用户身份来自 Authorization header，"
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
        try:
            payload = response.json()
            detail = str(payload.get("message") or detail)
        except ValueError:
            pass
        raise RuntimeError(f"业务工具失败 HTTP {response.status_code}：{detail}")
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


def main() -> None:
    mcp.run(
        transport="streamable-http",
        host=settings.mcp_server_host,
        port=settings.mcp_server_port,
        streamable_http_path="/mcp",
    )


if __name__ == "__main__":
    main()
