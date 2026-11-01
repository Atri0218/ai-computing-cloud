"""对话助手接口：带历史会话的知识库问答。

会话是用户私有数据，路由上没有"看别人会话"的口子：
所有读写都先按 (id, user_id) 取回，取不到就 404，与"会话不存在"同一响应。

/chat 的每一轮都会调用生成端（按 token 计费、不重试），
所以提问接口失败时原样返回 503，由用户决定是否重问，服务端不静默补费。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.api.deps import ChatServiceDep, CurrentUser, PaginationDep, require_permissions
from app.core.response import UnifiedApiRoute
from app.schemas.chat import (
    ChatAnswerOut,
    ChatAskIn,
    ChatMessageOut,
    ChatSessionCreateIn,
    ChatSessionOut,
    ChatSessionRenameIn,
)
from app.schemas.common import Page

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
    response_model=ChatAnswerOut,
    summary="在会话里提问（检索 + 历史 + 生成）",
)
async def ask(
    session_id: int, payload: ChatAskIn, service: ChatServiceDep, user: CurrentUser
) -> ChatAnswerOut:
    """一问一答一起返回。超出记忆窗口的早期轮次不会送入模型，
    但仍完整保存在历史里，history_dropped 说明这一轮有几条消息被截在外面。"""
    return await service.ask(session_id, payload, user_id=user.id, role=user.role)
