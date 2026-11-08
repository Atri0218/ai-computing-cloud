"""Agent 内部共享契约：工具、预算、上下文与可观察结果。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

ToolSource = Literal["local", "mcp"]
RunStatus = Literal["succeeded", "failed", "stopped"]


class ToolExecutionError(Exception):
    """工具边界的稳定异常，Agent 只能依据它如实答复，不能把失败当成功。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class BudgetExceededError(ToolExecutionError):
    def __init__(self, max_calls: int) -> None:
        super().__init__(
            "tool_budget_exceeded",
            f"已达到本任务最多 {max_calls} 次工具调用，执行已停止",
        )


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    source: ToolSource
    timeout_seconds: int

    def openai_schema(self, *, exclude_fields: set[str] | None = None) -> dict[str, Any]:
        """转成 OpenAI Function Calling 的 tools 条目。"""
        schema = self.args_model.model_json_schema()
        schema.pop("title", None)
        schema.pop("description", None)
        if exclude_fields:
            properties = schema.get("properties", {})
            for field_name in exclude_fields:
                properties.pop(field_name, None)
            required = [name for name in schema.get("required", []) if name not in exclude_fields]
            if required:
                schema["required"] = required
            else:
                schema.pop("required", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": schema,
            },
        }


@dataclass
class RunBudget:
    max_tool_calls: int
    max_replans: int
    tool_calls: int = 0
    replans: int = 0
    started_monotonic: float = field(default_factory=time.monotonic)

    def consume_tool(self) -> None:
        if self.tool_calls >= self.max_tool_calls:
            raise BudgetExceededError(self.max_tool_calls)
        self.tool_calls += 1

    def consume_replan(self) -> bool:
        if self.replans >= self.max_replans:
            return False
        self.replans += 1
        return True

    def check_deadline(self, timeout_seconds: int) -> None:
        elapsed = time.monotonic() - self.started_monotonic
        if elapsed >= timeout_seconds:
            raise ToolExecutionError(
                "run_timeout",
                f"任务执行超过 {timeout_seconds} 秒，已停止且不会声称完成",
            )


@dataclass(frozen=True)
class RunContext:
    """一次 Agent 运行的受信任上下文。

    ``access_token`` 只用于 MCP Client 的内部 HTTP Authorization，不能发给模型，也不能
    写进步骤、Trace 参数或错误消息。工具参数里没有 user_id/role/customer_id。
    """

    user_id: int
    role: str
    access_token: str = field(repr=False)
    trace_id: str
    top_k: int = 5


@dataclass
class ToolObservation:
    tool_name: str
    data: dict[str, Any]
    citations: list[dict[str, Any]] = field(default_factory=list)
    elapsed_ms: int = 0
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class AgentExecutionResult:
    status: RunStatus
    answer: str
    stop_reason: str
    route_skill: str | None = None
    plan: list[dict[str, Any]] | None = None
    citations: list[dict[str, Any]] = field(default_factory=list)
    error_code: str | None = None


class StepSink:
    """运行记录接口。测试可以替换成内存实现。"""

    async def emit(
        self,
        *,
        kind: str,
        node: str | None = None,
        tool_name: str | None = None,
        arguments: dict[str, Any] | None = None,
        result: dict[str, Any] | list[Any] | str | None = None,
        success: bool | None = None,
        elapsed_ms: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        detail: str | None = None,
    ) -> None:
        raise NotImplementedError
