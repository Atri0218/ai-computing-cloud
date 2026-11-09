"""Agent 本地运行记录器。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from app.agents.contracts import StepSink
from app.db.uow import UnitOfWork
from app.models.agent_run import AgentRun
from app.models.agent_step import AgentStep

_SECRET_KEYS = {
    "access_token",
    "authorization",
    "api_key",
    "password",
    "password_hash",
    "refresh_token",
    "token",
}


def redact_json(value: Any, *, depth: int = 0) -> Any:
    """递归脱敏并限制记录体量，避免步骤表变成另一个秘密存储。"""
    if depth > 6:
        return "[truncated]"
    if isinstance(value, dict):
        return {
            str(key): (
                "[redacted]"
                if str(key).lower() in _SECRET_KEYS
                else redact_json(item, depth=depth + 1)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_json(item, depth=depth + 1) for item in value[:50]]
    if isinstance(value, str):
        return value if len(value) <= 2000 else value[:2000] + "…"
    return value


class DatabaseStepSink(StepSink):
    """按顺序写入 t_agent_step，并逐条提交。"""

    def __init__(
        self,
        uow: UnitOfWork,
        run: AgentRun,
        *,
        on_step: Callable[[AgentStep], Awaitable[None]] | None = None,
    ) -> None:
        self._uow = uow
        self._run = run
        self._on_step = on_step
        self._seq = 0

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
        self._seq += 1
        step = await self._uow.agent_steps.add(
            AgentStep(
                run_id=self._run.id,
                seq=self._seq,
                kind=kind,
                node=node,
                tool_name=tool_name,
                arguments=redact_json(arguments),
                result=redact_json(result),
                success=success,
                elapsed_ms=elapsed_ms,
                error_code=error_code,
                error_message=(error_message or "")[:512] or None,
                detail=(detail or "")[:4000] or None,
            )
        )
        await self._uow.commit()
        # SSE 只在步骤已经落库后广播：前端看到的轨迹与事后审计记录来自同一行，
        # 不能出现页面“执行成功”但数据库没有证据的两套事实。
        if self._on_step is not None:
            await self._on_step(step)


async def finish_run(
    uow: UnitOfWork,
    run: AgentRun,
    *,
    status: str,
    answer: str | None,
    stop_reason: str | None,
    route_skill: str | None = None,
    plan: list[dict[str, Any]] | None = None,
    citations: list[dict[str, Any]] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> AgentRun:
    run.status = status
    run.final_answer = answer
    run.stop_reason = stop_reason
    run.route_skill = route_skill
    run.plan = plan
    run.citations = citations or None
    run.error_code = error_code
    run.error_message = error_message
    run.finished_at = datetime.now()
    await uow.commit()
    return run
