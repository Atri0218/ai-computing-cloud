"""Agent 侧 MCP Client。"""

from __future__ import annotations

import asyncio
from typing import Any

from langsmith import traceable
from mcp.client import Client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from app.agents.contracts import ToolExecutionError
from app.agents.tracing import configure_langsmith
from app.core.config import settings


def _trace_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    """LangSmith 只记录工具名和业务参数，不记录令牌或 HTTP 客户端。"""
    return {"tool_name": inputs.get("name"), "arguments": inputs.get("arguments")}


def _leaf_exception(exc: BaseException) -> BaseException:
    """展开 ExceptionGroup，给用户展示最内层可操作的连接错误。"""
    if isinstance(exc, BaseExceptionGroup):
        for child in exc.exceptions:
            return _leaf_exception(child)
    return exc


class McpToolClient:
    """每次调用建立一次 Streamable HTTP MCP 会话。

    Bearer Token 放在 transport header 中，不经过模型；MCP Server 再用它调用现有后端，
    因此客户数据隔离仍由 ``customer_scope`` 执行。
    """

    def __init__(self, access_token: str, *, url: str | None = None) -> None:
        self._access_token = access_token
        self._url = url or settings.mcp_url

    @traceable(name="mcp_tool_call", run_type="tool", process_inputs=_trace_inputs)
    async def call(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        configure_langsmith()
        headers = {"Authorization": f"Bearer {self._access_token}"}
        if settings.mcp_shared_key:
            headers["X-MCP-Key"] = settings.mcp_shared_key
        if extra_headers:
            headers.update(extra_headers)
        timeout = settings.agent_tool_timeout_seconds
        http_client = create_mcp_http_client(headers=headers)
        try:
            async with (
                http_client,
                # Client 接收的是“传输上下文管理器”，不是已经展开的 (read, write) 元组。
                # 由 Client 自己进入 streamable_http_client，才能正确完成初始化握手。
                Client(streamable_http_client(self._url, http_client=http_client)) as client,
            ):
                result = await asyncio.wait_for(
                    client.call_tool(name, arguments),
                    timeout=timeout,
                )
        except TimeoutError as exc:
            raise ToolExecutionError(
                "tool_timeout", f"MCP 工具 {name} 超过 {timeout} 秒未返回，系统不可用"
            ) from exc
        except Exception as exc:
            leaf = _leaf_exception(exc)
            raise ToolExecutionError(
                "mcp_unavailable",
                (
                    f"MCP 工具服务不可用：{type(leaf).__name__}: {leaf}。"
                    "请确认 MCP Server 已在 8010 端口启动，本次没有取得业务结果"
                ),
            ) from exc

        if result.is_error:
            detail = "".join(
                getattr(item, "text", "") for item in result.content if hasattr(item, "text")
            )
            raise ToolExecutionError("tool_failed", detail or f"MCP 工具 {name} 执行失败")
        if result.structured_content is not None:
            data = result.structured_content
            if isinstance(data, dict) and data.get("__tool_error__"):
                raise ToolExecutionError(
                    str(data.get("error_code") or "tool_failed"),
                    str(data.get("message") or f"MCP 工具 {name} 执行失败"),
                )
            return data
        text = "".join(
            getattr(item, "text", "") for item in result.content if hasattr(item, "text")
        )
        if not text:
            raise ToolExecutionError("empty_tool_result", f"MCP 工具 {name} 返回空结果")
        return {"text": text}
