"""Dify 工作流客户端。"""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.agents.contracts import ToolExecutionError
from app.core.config import settings


class DifyClient:
    """调用固定的 Dify Workflow，不接受模型传入 URL 或 Workflow ID。"""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        workflow_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = (base_url if base_url is not None else settings.dify_base_url).rstrip("/")
        self._api_key = api_key if api_key is not None else settings.dify_api_key
        self._workflow_key = (
            workflow_key if workflow_key is not None else settings.dify_report_workflow_key
        )
        self._transport = transport

    async def run_monthly_report(self, *, facts: dict[str, object], focus: str) -> dict[str, Any]:
        if not self._base_url or not self._api_key:
            raise ToolExecutionError(
                "dify_not_configured",
                "Dify 工作流未配置（DIFY_BASE_URL / DIFY_API_KEY）",
            )
        url = f"{self._base_url}/v1/workflows/run"
        payload = {
            "inputs": {
                # Dify Start 节点字段是 String，dict 不能直接跨 JSON 协议传入。
                # 这里显式序列化，避免 requests 把对象写入后引发类型不匹配。
                "facts_json": json.dumps(facts, ensure_ascii=False, default=str),
                "focus": focus,
            },
            "response_mode": "blocking",
            "user": f"agent-{self._workflow_key or 'workflow'}",
        }
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(settings.dify_timeout_seconds),
                headers={"Authorization": f"Bearer {self._api_key}"},
                transport=self._transport,
            ) as client:
                response = await client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise ToolExecutionError(
                "dify_unavailable", f"Dify 工作流不可用：{type(exc).__name__}"
            ) from exc
        if response.status_code != 200:
            raise ToolExecutionError("dify_failed", f"Dify 工作流返回 HTTP {response.status_code}")
        body = response.json()
        data = body.get("data") or {}
        if data.get("status") not in (None, "succeeded"):
            raise ToolExecutionError("dify_failed", f"Dify 工作流执行状态为 {data.get('status')}")
        outputs = data.get("outputs")
        if not isinstance(outputs, dict):
            raise ToolExecutionError("dify_empty", "Dify 工作流未返回结构化输出")
        return outputs
