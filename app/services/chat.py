"""对话助手服务：带历史会话的检索增强问答（第 11 个模块）。

一轮提问五步：取回自己的会话 → 召回资料 → 组记忆窗口 → 流式生成 → 一问一答同事务落库。
生成阶段以事件形式产出（``delta`` 逐字增量、``done`` 定稿），由接口层封装成 SSE 下发。

四个刻意的取舍：
1. 检索走 KbService.retrieve，不自己实现。与 /kb/ask 共用同一个嵌入模型、
   同一套孤块过滤，"知识库查得到但聊天查不到"这类差异就不可能出现；
2. 每一轮都检索（而不是只在首轮检索）。追问里的指代要靠历史理解，
   但事实必须重新召回——"那 PUE 怎么算"如果不重新检索，模型就会拿上一轮的资料硬编。
   检索用的问句先过一次改写（``_retrieval_query``）：带指代的原句直接嵌入必然召回错的东西，
   代价是每个追问轮多一次 LLM 调用；这次调用失败只回退原问题，不打断这一轮问答；
3. 准备工作（归属校验、改写、检索）留在流开始之前。这一段要么成功、要么还能返回
   真正的 404/503；一旦开始逐字下发，HTTP 状态码就发出去了，之后只能靠 ``error`` 事件报；
4. 生成失败时不落库。半途留一条没有回答的提问，下一轮历史里就出现"问了没答"的悬空轮，
   模型会去补答自己上一轮的问题；一问一答同事务写入，失败就整轮不出现。
   流式尤其如此：正文是边生成边下发的，落库永远排在最后一个事件之前。
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.core.logging import get_logger
from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import NotFoundError, ServiceUnavailableError
from app.models.chat_message import ChatMessage
from app.models.chat_session import ChatSession
from app.schemas.chat import (
    ChatAnswerOut,
    ChatAskIn,
    ChatMessageOut,
    ChatSessionCreateIn,
    ChatSessionOut,
)
from app.schemas.common import Page
from app.services.chat_memory import estimate_tokens, trim_history
from app.services.kb import KbService
from app.services.kb_guard import sanitize_answer
from app.services.kb_llm import LlmClient, Reference, build_context, build_messages

logger = get_logger("chat")

# 送进记忆窗口前先取回的条数上限：窗口按 token 截、不按条数截，
# 所以这里要取够（100 条 ≈ 远大于 3000 token），否则预算用不满还自以为"历史完整"。
HISTORY_FETCH_LIMIT = 100

# 标题占位：新建会话时还没有问题，首个提问后把它替换成问题前缀
DEFAULT_TITLE = "新会话"
TITLE_MAX_LEN = 30


@dataclass
class PreparedTurn:
    """一轮问答在"开始生成之前"的全部成果。

    单独成一个对象而不是让接口层穿一堆参数：``context`` 必须和喂给模型的 ``<knowledge>``
    是同一份字符串，出处闸门是按它逐字比对的。接口层只该拿到"生成需要的东西"，
    不该有机会自己拼一份上下文。
    """

    session: ChatSession
    question: str
    role: str | None
    context: str
    citations: list[dict[str, Any]]
    history: list[tuple[str, str]]
    history_kept: int
    history_dropped: int


class ChatService:
    """会话与消息的业务编排。归属校验全部落在 SQL 侧（get_owned）。"""

    def __init__(self, uow: UnitOfWork, *, kb: KbService, llm: LlmClient | None = None) -> None:
        self._uow = uow
        self._kb = kb
        self._llm = llm or LlmClient()

    # ------------------------------ 会话 ------------------------------
    async def list_sessions(
        self, pagination: PaginationParams, *, user_id: int
    ) -> Page[ChatSessionOut]:
        rows, total = await self._uow.chat_sessions.paginate_owned(
            user_id, offset=pagination.offset, limit=pagination.page_size
        )
        return Page[ChatSessionOut](
            items=[ChatSessionOut.model_validate(row) for row in rows],
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    async def create_session(self, payload: ChatSessionCreateIn, *, user_id: int) -> ChatSessionOut:
        session = await self._uow.chat_sessions.add(
            ChatSession(user_id=user_id, title=(payload.title or DEFAULT_TITLE)[:255])
        )
        await self._uow.commit()
        return ChatSessionOut.model_validate(session)

    async def get_session(self, session_id: int, *, user_id: int) -> ChatSessionOut:
        return ChatSessionOut.model_validate(await self._get_owned(session_id, user_id))

    async def rename_session(self, session_id: int, *, user_id: int, title: str) -> ChatSessionOut:
        session = await self._get_owned(session_id, user_id)
        session.title = title[:255]
        await self._uow.commit()
        return ChatSessionOut.model_validate(session)

    async def delete_session(self, session_id: int, *, user_id: int) -> dict[str, Any]:
        """删会话。消息行由外键 ON DELETE CASCADE 带走，不需要逐条删。"""
        session = await self._get_owned(session_id, user_id)
        removed = session.message_count
        await self._uow.chat_sessions.delete(session)
        await self._uow.commit()
        return {"deleted": session_id, "removed_messages": removed}

    # ------------------------------ 消息 ------------------------------
    async def list_messages(
        self, session_id: int, *, user_id: int, pagination: PaginationParams
    ) -> Page[ChatMessageOut]:
        await self._get_owned(session_id, user_id)
        rows, total = await self._uow.chat_messages.paginate(
            filters={"session_id": session_id},
            offset=pagination.offset,
            limit=pagination.page_size,
            order_by="id",
        )
        return Page[ChatMessageOut](
            items=[ChatMessageOut.model_validate(row) for row in rows],
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    # ------------------------------ 提问 ------------------------------
    async def prepare_turn(
        self, session_id: int, payload: ChatAskIn, *, user_id: int, role: str | None = None
    ) -> PreparedTurn:
        """把生成前必须完成的四步做完：校验归属、取历史、改写问句、召回资料。

        这四步刻意留在流外面：它们失败的代价是"这一轮根本不该开始"，
        而那时 HTTP 状态码还没发出去，仍然能回一个干净的 404/503。
        检索用的是改写后的独立问句，送给模型的正文里保留用户原话。
        """
        session = await self._get_owned(session_id, user_id)

        history = await self._history(session.id)
        kept = trim_history(history)
        query = await self._retrieval_query(payload.question, kept)
        hits, names = await self._kb.retrieve(query, payload.top_k, payload.document_id)
        references = [
            Reference(
                no=index,
                document_name=names.get(hit.document_id, f"文档 {hit.document_id}"),
                text=hit.text,
                page_no=hit.page_no,
                section_title=hit.section_title,
            )
            for index, hit in enumerate(hits, start=1)
        ]
        citations = [
            {
                "ref_no": ref.no,
                "chunk_id": hit.chunk_id,
                "document_id": hit.document_id,
                "document_name": names.get(hit.document_id),
                "chunk_index": hit.chunk_index,
                "page_no": hit.page_no,
                "section_title": hit.section_title,
                "similarity": round(hit.similarity, 4),
            }
            for ref, hit in zip(references, hits, strict=True)
        ]

        return PreparedTurn(
            session=session,
            question=payload.question,
            role=role,
            context=build_context(references),
            citations=citations,
            history=kept,
            history_kept=len(kept),
            history_dropped=len(history) - len(kept),
        )

    async def stream_turn(self, turn: PreparedTurn) -> AsyncGenerator[dict[str, Any], None]:
        """流式生成这一轮的答案，逐段 yield 事件；最后一个事件是 ``done``。

        闸门是事后判定，只能在正文全部到手后才能核对，所以 ``delta`` 里下发的是模型原文，
        清洗后的定稿随 ``done`` 一起给出并落库——界面以 ``done`` 为准整段替换。
        参考资料不进流：它要跟着定稿一起写进消息行，提前给出只能是个会被替换的副本。
        """
        started = time.perf_counter()
        pieces: list[str] = []
        async for piece in self._llm.chat_stream(
            build_messages(
                question=turn.question,
                context=turn.context,
                history=turn.history,
                role=turn.role,
            )
        ):
            pieces.append(piece)
            yield {"event": "delta", "data": {"text": piece}}

        # elapsed_ms 的量程与 JSON 版一致：只覆盖生成 + 闸门，不含前面的改写和检索
        answer_text, _ = sanitize_answer("".join(pieces), turn.context)
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        out = await self._persist_turn(
            turn.session,
            question=turn.question,
            answer=answer_text,
            citations=turn.citations,
            elapsed_ms=elapsed_ms,
            history_kept=turn.history_kept,
            history_dropped=turn.history_dropped,
        )
        yield {"event": "done", "data": out.model_dump(mode="json")}

    async def _retrieval_query(self, question: str, kept: list[tuple[str, str]]) -> str:
        """追问先补全成独立问句再去检索；首轮没有历史，不调这次改写。

        改写失败只回退原问题：这一路是为了提高召回质量，
        为它把整轮问答打断，代价比"这一轮检索得差一点"大。
        """
        if not kept:
            return question
        try:
            return await self._llm.rewrite_query(question, kept)
        except ServiceUnavailableError as exc:
            logger.warning("检索问句改写失败，按原问题检索: %s", exc)
            return question

    async def _history(self, session_id: int) -> list[tuple[str, str]]:
        """取回最近若干条消息，按"旧 → 新"的角色序列返回。"""
        rows = await self._uow.chat_messages.recent(session_id, HISTORY_FETCH_LIMIT)
        return [(row.role, row.content) for row in rows]

    async def _persist_turn(
        self,
        session: ChatSession,
        *,
        question: str,
        answer: str,
        citations: list[dict[str, Any]],
        elapsed_ms: int,
        history_kept: int,
        history_dropped: int,
    ) -> ChatAnswerOut:
        """一问一答同事务写入，并同步会话上的冗余统计列。"""
        now = datetime.now()
        # 逐条 add：仓储的 add 会 flush + refresh，created_at 由数据库时钟生成，
        # 不 refresh 就拿不到时间，出参里这一列会是 None
        question_row = await self._uow.chat_messages.add(
            ChatMessage(
                session_id=session.id,
                role="user",
                content=question,
                token_count=estimate_tokens(question),
            )
        )
        answer_row = await self._uow.chat_messages.add(
            ChatMessage(
                session_id=session.id,
                role="assistant",
                content=answer,
                token_count=estimate_tokens(answer),
                citations=citations or None,
                llm_model=self._llm.model,
                elapsed_ms=elapsed_ms,
            )
        )

        if session.title == DEFAULT_TITLE:
            session.title = self._derive_title(question)
        session.message_count += 2
        session.last_message_at = now
        session.llm_model = self._llm.model

        # 必须在这里显式提交，不能等 UoW 依赖收尾：FastAPI 0.143 把依赖的 AsyncExitStack
        # 放在 request.scope 里，其 __aexit__ 在响应交付之后才执行，也就是说 get_uow 的
        # commit 晚于"客户端已拿到答案"。下一轮提问是一个新事务、新快照，
        # 若上一轮还悬在未提交事务里，_history 就读不到刚生成的那一问一答。
        await self._uow.commit()

        return ChatAnswerOut(
            session_id=session.id,
            question=ChatMessageOut.model_validate(question_row),
            answer=ChatMessageOut.model_validate(answer_row),
            history_kept=history_kept,
            history_dropped=history_dropped,
        )

    @staticmethod
    def _derive_title(question: str) -> str:
        stripped = " ".join(question.split())
        return stripped[:TITLE_MAX_LEN] + "…" if len(stripped) > TITLE_MAX_LEN else stripped

    async def _get_owned(self, session_id: int, user_id: int) -> ChatSession:
        """取自己的会话；别人的会话按"不存在"处理，不泄露该 ID 是否存在。"""
        session = await self._uow.chat_sessions.get_owned(session_id, user_id)
        if session is None:
            raise NotFoundError("会话", session_id)
        return session
