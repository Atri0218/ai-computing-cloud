"""多 Agent API。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator
from contextlib import suppress
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.api.deps import (
    AccessToken,
    AgentServiceDep,
    CurrentUser,
    PaginationDep,
    require_permissions,
)
from app.core.logging import get_logger
from app.core.response import UnifiedApiRoute, dumps
from app.exceptions import AppError
from app.models.agent_run import AgentRun
from app.models.agent_step import AgentStep
from app.schemas.agent import AgentInfo, AgentRunIn, AgentRunOut, AgentRunPage, AgentStepOut
from app.services.agents import AgentService

logger = get_logger("agents.api")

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


@router.post(
    "/{agent_key}/runs/stream",
    summary="流式执行 Agent（SSE：started / step / final / done）",
    response_class=StreamingResponse,
)
async def stream_agent(
    request: Request,
    agent_key: str,
    payload: AgentRunIn,
    service: AgentServiceDep,
    user: CurrentUser,
    access_token: AccessToken,
) -> StreamingResponse:
    """执行过程按可观察步骤实时下发。

    Agent 是否存在、当前角色能否使用在响应头发出前校验，因此这两类错误仍是正常的
    404/403。开始执行后的工具/模型异常只能通过 ``error`` 事件报告，且运行记录会
    保留失败原因，不会把半截结果包装成成功。
    """
    service.assert_can_run(agent_key, user)
    trace_id = uuid.uuid4().hex
    request.state.trace_id = trace_id
    events = _stream_agent_events(
        service=service,
        agent_key=agent_key,
        payload=payload,
        user=user,
        access_token=access_token,
        trace_id=trace_id,
    )
    return StreamingResponse(
        _sse_frames(events),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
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


def _sse_frame(event: str, data: object) -> str:
    return f"event: {event}\ndata: {dumps(data).decode('utf-8')}\n\n"


async def _sse_frames(events: AsyncGenerator[dict[str, Any], None]) -> AsyncGenerator[str, None]:
    async for item in events:
        yield _sse_frame(str(item["event"]), item["data"])


async def _stream_agent_events(
    *,
    service: AgentService,
    agent_key: str,
    payload: AgentRunIn,
    user: Any,
    access_token: str,
    trace_id: str,
    heartbeat_seconds: float = 15.0,
) -> AsyncGenerator[dict[str, Any], None]:
    """把 AgentService 的回调桥接成异步事件流。

    业务执行放在独立 producer task 中，队列负责把回调实时送回 HTTP 响应；
    这样模型或工具调用期间不会等任务结束才一次性返回。心跳只用于避免代理把
    长时间无数据的长连接切断，不包含模型内部思维过程。
    """
    queue: asyncio.Queue[tuple[str, object] | None] = asyncio.Queue()

    async def on_started(run: AgentRun) -> None:
        await queue.put(
            (
                "started",
                {
                    "run_id": run.id,
                    "agent_key": run.agent_key,
                    "architecture": run.architecture,
                    "question": run.question,
                    "status": run.status,
                    "trace_id": run.trace_id,
                    "started_at": run.started_at,
                },
            )
        )

    async def on_step(step: AgentStep) -> None:
        await queue.put(("step", AgentStepOut.model_validate(step).model_dump(mode="json")))

    async def produce() -> None:
        try:
            result = await service.run(
                agent_key,
                payload,
                user,
                access_token,
                trace_id=trace_id,
                on_started=on_started,
                on_step=on_step,
            )
            data = result.model_dump(mode="json")
            await queue.put(("final", data))
            await queue.put(("done", data))
        except asyncio.CancelledError:
            raise
        except AppError as exc:
            await queue.put(("error", {"code": exc.code, "message": exc.message}))
        except Exception:
            logger.exception("Agent SSE 执行失败 agent=%s trace_id=%s", agent_key, trace_id)
            await queue.put(
                (
                    "error",
                    {
                        "code": "agent_stream_failed",
                        "message": "Agent 执行失败，系统未声称任务完成，请查看运行记录或系统日志",
                    },
                )
            )
        finally:
            with suppress(Exception):
                await queue.put(None)

    producer = asyncio.create_task(produce())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
            except TimeoutError:
                yield {"event": "heartbeat", "data": {"status": "running"}}
                continue
            if item is None:
                break
            event, data = item
            yield {"event": event, "data": data}
    finally:
        if not producer.done():
            producer.cancel()
        with suppress(asyncio.CancelledError):
            await producer
