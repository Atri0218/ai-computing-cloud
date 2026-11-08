"""对话助手接口：带历史会话的知识库问答。

会话是用户私有数据，路由上没有"看别人会话"的口子：
所有读写都先按 (id, user_id) 取回，取不到就 404，与"会话不存在"同一响应。

提问走 SSE 流式（``text/event-stream``），两类事件：``delta`` 是模型原文的逐段增量；
``done`` 是闸门清洗并落库后的定稿（含消息 id、参考资料与耗时）。
统一信封只包 ``application/json``（见 app/core/response.py），这里原样透传。

/chat 每一轮都会调用生成端（按 token 计费、不重试）：
改写和检索失败时 HTTP 状态码还没发出去，仍然是干净的 503；
一旦开始逐字下发就只能以 ``error`` 事件报，前端按事件里的 message 提示。
服务端不静默补费，也不留下"问了没答"的悬空轮。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.api.deps import ChatServiceDep, CurrentUser, PaginationDep, require_permissions
from app.core.logging import get_logger
from app.core.response import UnifiedApiRoute, dumps
from app.exceptions import AppError
from app.schemas.chat import (
    ChatAskIn,
    ChatMessageOut,
    ChatSessionCreateIn,
    ChatSessionOut,
    ChatSessionRenameIn,
)
from app.schemas.common import Page

logger = get_logger("chat.api")

router = APIRouter(
    prefix="/chat",
    tags=["对话助手"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("chat:use"))],
)


@router.get("/sessions", response_model=Page[ChatSessionOut], summary="会话列表")
async def list_sessions(
    pagination: PaginationDep, service: ChatServiceDep, user: CurrentUser
) -> Page[ChatSessionOut]:
    """最近活跃的会话在前，只返回自己的。"""
    return await service.list_sessions(pagination, user_id=user.id)


@router.post("/sessions", response_model=ChatSessionOut, status_code=201, summary="新建会话")
async def create_session(
    payload: ChatSessionCreateIn, service: ChatServiceDep, user: CurrentUser
) -> ChatSessionOut:
    return await service.create_session(payload, user_id=user.id)


@router.get("/sessions/{session_id}", response_model=ChatSessionOut, summary="会话详情")
async def get_session(
    session_id: int, service: ChatServiceDep, user: CurrentUser
) -> ChatSessionOut:
    return await service.get_session(session_id, user_id=user.id)


@router.patch("/sessions/{session_id}", response_model=ChatSessionOut, summary="重命名会话")
async def rename_session(
    session_id: int, payload: ChatSessionRenameIn, service: ChatServiceDep, user: CurrentUser
) -> ChatSessionOut:
    return await service.rename_session(session_id, user_id=user.id, title=payload.title)


@router.delete("/sessions/{session_id}", summary="删除会话及其全部消息")
async def delete_session(
    session_id: int, service: ChatServiceDep, user: CurrentUser
) -> dict[str, Any]:
    """历史消息一并删除（外键 ON DELETE CASCADE）：会话是用户视角的容器，
    留一堆查不到归属的消息没有意义。"""
    return await service.delete_session(session_id, user_id=user.id)


@router.get(
    "/sessions/{session_id}/messages",
    response_model=Page[ChatMessageOut],
    summary="会话历史消息",
)
async def list_messages(
    session_id: int,
    pagination: PaginationDep,
    service: ChatServiceDep,
    user: CurrentUser,
) -> Page[ChatMessageOut]:
    """按时间正序分页。前端首屏取最后一页即可看到最近的对话。"""
    return await service.list_messages(session_id, user_id=user.id, pagination=pagination)


@router.post(
    "/sessions/{session_id}/messages",
    summary="在会话里提问（SSE 流式：delta / done）",
    response_class=StreamingResponse,
)
async def ask(
    session_id: int, payload: ChatAskIn, service: ChatServiceDep, user: CurrentUser
) -> StreamingResponse:
    """一问一答一起返回，但答是逐字下发的。

    准备工作在返回响应头之前完成（归属校验、问句改写、检索），所以这几步失败
    仍是普通的 404/503；正文开始流动之后就只能靠 ``error`` 事件报错了。
    超出记忆窗口的早期轮次不会送入模型，但仍完整保存在历史里，
    ``done`` 事件的 history_dropped 说明这一轮有几条消息被截在外面。
    """
    turn = await service.prepare_turn(session_id, payload, user_id=user.id, role=user.role)
    return StreamingResponse(
        _sse_frames(service.stream_turn(turn)),
        media_type="text/event-stream",
        # 不缓存、且不许代理缓冲：nginx 默认会把响应攒满一个 buffer 才下发，
        # 那样浏览器要等整段答案写完才一次看到，流式就白做了。
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def _sse_frame(event: str, data: object) -> str:
    """一帧 SSE。中文不转义，与统一 JSON 序列化同一个口径。"""
    return f"event: {event}\ndata: {dumps(data).decode('utf-8')}\n\n"


async def _sse_frames(
    events: AsyncGenerator[dict[str, Any], None],
) -> AsyncGenerator[str, None]:
    """把服务层的事件字典封成 SSE 帧，并把中途的异常收敛成 ``error`` 事件。

    响应头在这里已经发出去了，异常不能再变成 5xx：静默断开的话，前端只知道
    "流没了 done"，分不清是服务出错还是网断了，所以必须给一条能显示的理由。
    """
    try:
        async for item in events:
            yield _sse_frame(item["event"], item["data"])
    except AppError as exc:
        logger.warning("流式问答中断 code=%s: %s", exc.code, exc.message)
        yield _sse_frame("error", {"code": exc.code, "message": exc.message})
    except Exception:
        logger.exception("流式问答未处理异常")
        yield _sse_frame("error", {"code": 15000, "message": "服务内部错误，请联系管理员"})
