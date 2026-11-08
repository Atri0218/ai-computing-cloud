"""对话助手单测：记忆窗口截断 + 一轮问答的编排与归属隔离。

和 test_kb 一样不碰 MySQL：仓储用替身，只验证"Service 决定要不要写、写成什么样"。
真实的多轮持久化、刷新后仍在，由端到端验证兜底。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime

import pytest
from app.exceptions import NotFoundError, ServiceUnavailableError
from app.models.chat_message import ChatMessage
from app.models.chat_session import ChatSession
from app.schemas.chat import ChatAnswerOut, ChatAskIn, ChatSessionCreateIn
from app.services.chat import ChatService
from app.services.chat_memory import estimate_tokens, trim_history
from app.services.kb_guard import MENU_MARKER
from app.services.kb_vector_store import VectorHit

# ------------------------------------------------------------------ token 估算


def test_estimate_tokens_counts_cjk_as_one_per_char() -> None:
    assert estimate_tokens("算力调度平台") == 6
    assert estimate_tokens("a" * 8) == 2
    # 混排：6 个汉字 + 8 个西文字符 ≈ 6 + 2
    assert estimate_tokens("算力调度平台abcdefgh") == 8


# -------------------------------------------------------------------- 记忆窗口


def _turn(index: int, *, chars: int = 40) -> list[tuple[str, str]]:
    return [
        ("user", f"第{index}问 {'指' * chars}"),
        ("assistant", f"第{index}答 {'答' * chars}"),
    ]


def test_trim_history_drops_whole_turns_from_the_oldest() -> None:
    history = [msg for index in range(1, 11) for msg in _turn(index)]
    # 每轮约 160 token（80 汉字 + 每条 4 的结构开销），预算 500 只留下最近 3 轮
    kept = trim_history(history, budget=500)

    assert 0 < len(kept) < len(history)
    assert len(kept) % 2 == 0, "不允许出现半轮"
    assert kept[0][0] == "user", "留下的第一段必须是提问，不能是没头的回答"
    assert kept[-1][1].startswith("第10答")
    assert [role for role, _ in kept] == ["user", "assistant"] * (len(kept) // 2)


def test_trim_history_keeps_the_newest_turn_even_when_it_overflows() -> None:
    """预算再小也留一轮：没有历史时"它""上面那条"这类指代必然失效。"""
    history = [msg for index in range(1, 6) for msg in _turn(index)]
    kept = trim_history(history, budget=1)

    assert len(kept) == 2
    assert kept[0][1].startswith("第5问")
    assert kept[1][0] == "assistant"


def test_trim_history_returns_empty_when_budget_is_zero() -> None:
    assert trim_history(_turn(1), budget=0) == []


def test_trim_history_default_budget_comes_from_settings() -> None:
    history = [msg for index in range(1, 201) for msg in _turn(index, chars=80)]
    kept = trim_history(history)
    assert 0 < len(kept) < len(history)
    # 正文本身要留在预算量级内（每条 4 token 的结构开销另计）
    assert sum(estimate_tokens(content) for _, content in kept) <= 3200


# ------------------------------------------------------------------ 编排替身


class _FakeMessages:
    """假消息仓储：记住写进来的行，不发 SQL。"""

    def __init__(self, rows: list[ChatMessage] | None = None) -> None:
        self.rows: list[ChatMessage] = list(rows or [])
        self._next_id = max((row.id or 0 for row in self.rows), default=0) + 1

    async def add(self, instance: ChatMessage) -> ChatMessage:
        instance.id = self._next_id
        self._next_id += 1
        now = datetime.now()
        instance.created_at = now
        instance.updated_at = now
        self.rows.append(instance)
        return instance

    async def recent(self, session_id: int, limit: int) -> list[ChatMessage]:
        return [row for row in self.rows if row.session_id == session_id][-limit:]

    async def paginate(self, **_kwargs: object) -> tuple[list[ChatMessage], int]:
        return list(self.rows), len(self.rows)


class _FakeSessions:
    def __init__(self, session: ChatSession) -> None:
        self.session = session
        self.added: list[ChatSession] = []
        self.deleted: list[int] = []

    async def get_owned(self, session_id: int, user_id: int) -> ChatSession | None:
        if self.session.id == session_id and self.session.user_id == user_id:
            return self.session
        return None

    async def add(self, instance: ChatSession) -> ChatSession:
        instance.id = 99
        instance.message_count = 0
        now = datetime.now()
        instance.created_at = now
        instance.updated_at = now
        self.added.append(instance)
        return instance

    async def paginate_owned(
        self, user_id: int, **_kwargs: object
    ) -> tuple[list[ChatSession], int]:
        return [self.session], 1

    async def delete(self, instance: ChatSession) -> None:
        self.deleted.append(instance.id)


class _FakeUow:
    def __init__(self, sessions: _FakeSessions, messages: _FakeMessages) -> None:
        self.chat_sessions = sessions
        self.chat_messages = messages
        self.commits = 0

    async def commit(self) -> None:
        # 写路径必须自己提交：依赖收尾的 commit 晚于响应交付，见 app/services/chat.py
        self.commits += 1


class _FakeKb:
    """检索替身：KbService 自己的召回过滤在 test_kb 里测。"""

    def __init__(self, hits: list[VectorHit], names: dict[int, str]) -> None:
        self._hits = hits
        self._names = names
        self.calls: list[tuple[str, int, int | None]] = []

    async def retrieve(
        self, query: str, top_k: int, document_id: int | None
    ) -> tuple[list[VectorHit], dict[int, str]]:
        self.calls.append((query, top_k, document_id))
        return self._hits[:top_k], self._names


class _FakeLlm:
    def __init__(
        self,
        answer: str = "按 [1] 是 25 元/卡时。",
        fail_with: str | None = None,
        rewritten: str = "算力包月套餐怎么计费？",
        rewrite_fail: bool = False,
    ) -> None:
        self.model = "qwen-plus"
        self.answer = answer
        self.fail_with = fail_with
        self.rewritten = rewritten
        self.rewrite_fail = rewrite_fail
        self.requests: list[list[dict[str, str]]] = []
        self.rewrite_calls: list[tuple[str, list[tuple[str, str]]]] = []

    async def chat_stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        self.requests.append(messages)
        if self.fail_with:
            raise ServiceUnavailableError(self.fail_with)
        # 故意拆成两段：整串一次性返回的话，"调用方真的在按流消费"这件事就没被测到
        half = len(self.answer) // 2
        yield self.answer[:half]
        yield self.answer[half:]

    async def rewrite_query(self, question: str, history) -> str:
        self.rewrite_calls.append((question, list(history)))
        if self.rewrite_fail:
            raise ServiceUnavailableError("改写服务不可用")
        return self.rewritten


def _session(*, owner_id: int = 7, title: str = "新会话", message_count: int = 0) -> ChatSession:
    return ChatSession(
        id=1,
        user_id=owner_id,
        title=title,
        message_count=message_count,
        last_message_at=None,
        # 真实库里由数据库时钟填，替身要给出值，否则 ChatSessionOut 校验不过
        created_at=datetime(2026, 10, 21, 9, 0, 0),
    )


def _hit(document_id: int = 1, index: int = 0) -> VectorHit:
    return VectorHit(
        chunk_id=f"doc{document_id}c{index}",
        document_id=document_id,
        chunk_index=index,
        text=f"文档{document_id}第{index}块。",
        similarity=0.87654321,
        page_no=3,
        section_title="2.3.2 节",
    )


class _Wiring:
    def __init__(
        self,
        service: ChatService,
        uow: _FakeUow,
        sessions: _FakeSessions,
        messages: _FakeMessages,
        kb: _FakeKb,
        llm: _FakeLlm,
    ) -> None:
        self.service = service
        self.uow = uow
        self.sessions = sessions
        self.messages = messages
        self.kb = kb
        self.llm = llm


def _wired(
    *,
    session: ChatSession | None = None,
    hits: list[VectorHit] | None = None,
    names: dict[int, str] | None = None,
    rows: list[ChatMessage] | None = None,
    answer: str = "按 [1] 是 25 元/卡时。",
    fail_with: str | None = None,
    rewritten: str = "算力包月套餐怎么计费？",
    rewrite_fail: bool = False,
) -> _Wiring:
    sessions, messages = _FakeSessions(session or _session()), _FakeMessages(rows)
    kb = _FakeKb(hits or [], names if names is not None else {1: "设计文档.pdf"})
    llm = _FakeLlm(
        answer=answer, fail_with=fail_with, rewritten=rewritten, rewrite_fail=rewrite_fail
    )
    uow = _FakeUow(sessions, messages)
    service = ChatService(uow, kb=kb, llm=llm)  # type: ignore[arg-type]
    return _Wiring(service, uow, sessions, messages, kb, llm)


async def _ask(
    service: ChatService,
    session_id: int,
    payload: ChatAskIn,
    *,
    user_id: int,
    role: str | None = None,
) -> ChatAnswerOut:
    """走完一整轮并把 ``done`` 事件还原成出参，让下面的用例仍按对象字段断言。

    顺带钉住一件事：done 的 data 必须是能过 ChatAnswerOut 校验的结构，
    那是前端唯一认的定稿格式。
    """
    turn = await service.prepare_turn(session_id, payload, user_id=user_id, role=role)
    done: dict | None = None
    async for event in service.stream_turn(turn):
        if event["event"] == "done":
            done = event["data"]
    assert done is not None, "流里没有 done 事件，前端会当成回答中断"
    return ChatAnswerOut.model_validate(done)


# ---------------------------------------------------------------------- 用例


async def test_ask_writes_both_rows_and_updates_session_counters() -> None:
    wired = _wired(hits=[_hit()])
    out = await _ask(wired.service, 1, ChatAskIn(question="GPU 单价多少？"), user_id=7)

    assert [row.role for row in wired.messages.rows] == ["user", "assistant"]
    assert wired.messages.rows[0].content == "GPU 单价多少？"
    assert wired.messages.rows[0].citations is None, "user 行不挂出处"
    assert wired.messages.rows[1].llm_model == "qwen-plus"
    assert wired.messages.rows[1].elapsed_ms is not None
    assert out.question.id < out.answer.id, "前端按 id 排序必须问在答前"

    session = wired.sessions.session
    assert session.message_count == 2
    assert session.last_message_at is not None
    assert session.llm_model == "qwen-plus"
    assert wired.uow.commits == 1, "写路径必须自己提交，否则下一轮读不到这一轮"


async def test_ask_names_the_session_after_the_first_question() -> None:
    wired = _wired(hits=[_hit()])
    await _ask(
        wired.service,
        1,
        ChatAskIn(question="请详细说明智算平台的算力调度策略包含哪些层级和优先级"),
        user_id=7,
    )
    title = wired.sessions.session.title
    assert title != "新会话"
    assert title.startswith("请详细说明")
    assert len(title) <= 31, "标题取问题前缀，超长要截断"


async def test_ask_keeps_an_explicit_title() -> None:
    wired = _wired(session=_session(title="机柜温控专项"), hits=[_hit()])
    await _ask(wired.service, 1, ChatAskIn(question="PUE 怎么算？"), user_id=7)
    assert wired.sessions.session.title == "机柜温控专项"


async def test_ask_retrieves_every_turn_and_feeds_trimmed_history() -> None:
    history = [
        ChatMessage(
            id=index * 2 + offset,
            session_id=1,
            role=role,
            content=f"第{index}{'问' if role == 'user' else '答'} {'内' * 80}",
            token_count=90,
        )
        for index in range(1, 30)
        for offset, role in ((0, "user"), (1, "assistant"))
    ]
    wired = _wired(hits=[_hit()], rows=history)
    out = await _ask(wired.service, 1, ChatAskIn(question="那包月呢？", top_k=3), user_id=7)

    # 带指代的原句直接嵌入必然召回错的东西：检索用改写句，正文里仍保留用户原话
    assert wired.llm.rewrite_calls[0][0] == "那包月呢？"
    assert wired.kb.calls == [("算力包月套餐怎么计费？", 3, None)], "每轮都要重新检索"
    sent = wired.llm.requests[0]
    assert sent[0]["role"] == "system"
    assert sent[-1]["role"] == "user"
    assert "那包月呢？" in sent[-1]["content"]
    assert out.history_kept < len(history)
    assert out.history_dropped == len(history) - out.history_kept
    turned = sent[1:-1]
    assert [m["role"] for m in turned] == ["user", "assistant"] * (len(turned) // 2)
    assert turned[0]["content"].startswith("第"), "历史原文回喂，不做摘要改写"


async def test_first_turn_does_not_pay_for_a_rewrite() -> None:
    """没有历史就没有指代可消，这次前置调用纯属白花钱。"""
    wired = _wired(hits=[_hit()])
    await _ask(wired.service, 1, ChatAskIn(question="GPU 单价多少？"), user_id=7)

    assert wired.llm.rewrite_calls == []
    assert wired.kb.calls[0][0] == "GPU 单价多少？"


async def test_rewrite_failure_falls_back_to_the_original_question() -> None:
    """改写只服务于召回质量，它挂了不该把整轮问答打断。"""
    rows = [
        ChatMessage(id=1, session_id=1, role="user", content="算力服务怎么收费？", token_count=8),
        ChatMessage(
            id=2, session_id=1, role="assistant", content="按 GPU 卡时计费。", token_count=8
        ),
    ]
    wired = _wired(hits=[_hit()], rows=rows, rewrite_fail=True)
    out = await _ask(wired.service, 1, ChatAskIn(question="那包月呢？"), user_id=7)

    assert len(wired.llm.rewrite_calls) == 1
    assert wired.kb.calls[0][0] == "那包月呢？"
    assert out.answer.content.startswith("按 [1]")


async def test_ask_stores_citation_snapshot_on_assistant_row() -> None:
    wired = _wired(hits=[_hit(1, 0), _hit(1, 1)])
    out = await _ask(wired.service, 1, ChatAskIn(question="能效怎么算？"), user_id=7)

    citations = wired.messages.rows[1].citations
    assert [row.ref_no for row in out.answer.citations or []] == [1, 2]
    assert citations is not None
    assert citations[0] == {
        "ref_no": 1,
        "chunk_id": "doc1c0",
        "document_id": 1,
        "document_name": "设计文档.pdf",
        "chunk_index": 0,
        "page_no": 3,
        "section_title": "2.3.2 节",
        "similarity": 0.8765,
    }
    assert "[1] （设计文档.pdf / 2.3.2 节 / 第 3 页）" in wired.llm.requests[0][-1]["content"]


async def test_ask_persists_no_page_name_that_the_retrieved_knowledge_lacks() -> None:
    """落库的是答案正文本身：模型顺手补的菜单名必须在写库前就地被降级，
    否则历史里会留下一条"看起来有出处"的假路径，下一轮还会被当成事实引用。"""
    wired = _wired(hits=[_hit()], answer="GPU 单价 25 元/卡时 [1]，在计费中心 > 套餐价目页面核对。")
    out = await _ask(wired.service, 1, ChatAskIn(question="GPU 单价多少？"), user_id=7)

    assert "套餐价目" not in out.answer.content and MENU_MARKER in out.answer.content
    assert "25 元/卡时 [1]" in out.answer.content
    assert wired.messages.rows[1].citations[0]["chunk_id"] == "doc1c0"


async def test_stream_deltas_are_raw_text_and_done_is_the_guarded_final() -> None:
    """闸门要拿到全文才能逐字核对，所以 ``delta`` 下发的是模型原文、``done`` 才是定稿。

    这条边界就是"收尾那一下会有一次替换"的由来：界面按 done 整段覆盖，落库的也必须是 done，
    否则假路径会先进历史、下一轮被当成资料引用。
    """
    raw = "GPU 单价 25 元/卡时 [1]，在计费中心 > 套餐价目页面核对。"
    wired = _wired(hits=[_hit()], answer=raw)
    turn = await wired.service.prepare_turn(1, ChatAskIn(question="GPU 单价多少？"), user_id=7)

    deltas: list[str] = []
    done: dict | None = None
    async for event in wired.service.stream_turn(turn):
        if event["event"] == "delta":
            deltas.append(event["data"]["text"])
        else:
            done = event["data"]

    assert "".join(deltas) == raw, "逐段拼接必须等于模型原文，流里不做任何加工"
    assert done is not None and MENU_MARKER in done["answer"]["content"]
    assert "套餐价目" not in done["answer"]["content"]
    assert wired.messages.rows[1].content == done["answer"]["content"]


async def test_ask_without_hits_still_asks_the_model_but_declares_no_sources() -> None:
    """对话场景不能像 /kb/ask 那样直接拒答：用户会追问"那你自己说"，
    所以照样生成，但提示词里写明本轮没有资料、结论缺少文档依据。"""
    wired = _wired(hits=[])
    out = await _ask(wired.service, 1, ChatAskIn(question="今天天气如何？"), user_id=7)

    prompt = wired.llm.requests[0][-1]["content"]
    assert "（无）" in prompt and "缺少文档依据" in prompt
    assert out.answer.citations is None


async def test_closing_the_stream_before_done_persists_nothing() -> None:
    """客户端中途断开：已经吐过字，但那一轮仍然不能落库。

    浏览器关连接是流式特有的失败方式（既不是 503 也不是空答案），
    留半截答案进历史，下一轮模型会把它当成自己说过的结论接着编。
    """
    wired = _wired(hits=[_hit()])
    turn = await wired.service.prepare_turn(1, ChatAskIn(question="GPU 单价多少？"), user_id=7)
    events = wired.service.stream_turn(turn)
    assert (await events.__anext__())["event"] == "delta", "至少已经下发过一个分片"

    await events.aclose()

    assert wired.messages.rows == []
    assert wired.sessions.session.message_count == 0
    assert wired.uow.commits == 0


async def test_ask_failure_persists_nothing() -> None:
    """生成失败不能留下"问了没答"的悬空轮：整轮不落库，用户重问即可。"""
    wired = _wired(hits=[_hit()], fail_with="百炼 503")
    with pytest.raises(ServiceUnavailableError, match="百炼 503"):
        await _ask(wired.service, 1, ChatAskIn(question="GPU 单价？"), user_id=7)
    assert wired.messages.rows == []
    assert wired.sessions.session.message_count == 0
    assert wired.uow.commits == 0


async def test_ask_on_foreign_session_is_not_found() -> None:
    wired = _wired(session=_session(owner_id=7), hits=[_hit()])
    with pytest.raises(NotFoundError):
        await _ask(wired.service, 1, ChatAskIn(question="?"), user_id=8)
    assert wired.messages.rows == []
    assert wired.kb.calls == [], "越权请求不该走到检索那一步"


async def test_create_session_uses_placeholder_title() -> None:
    wired = _wired()
    out = await wired.service.create_session(ChatSessionCreateIn(), user_id=7)
    assert out.title == "新会话"
    assert wired.sessions.added[0].user_id == 7


async def test_delete_session_reports_removed_messages() -> None:
    wired = _wired(session=_session(message_count=6))
    result = await wired.service.delete_session(1, user_id=7)
    assert result == {"deleted": 1, "removed_messages": 6}
    assert wired.sessions.deleted == [1]


async def test_rename_session_commits_before_responding() -> None:
    """改完立读必须看到新标题：依赖收尾的 commit 晚于响应交付，这里要自己提交。"""
    wired = _wired(session=_session(title="新会话"))
    out = await wired.service.rename_session(1, user_id=7, title="算力定价讨论")
    assert out.title == "算力定价讨论"
    assert wired.sessions.session.title == "算力定价讨论"
    assert wired.uow.commits == 1


async def test_rename_foreign_session_is_not_found() -> None:
    wired = _wired(session=_session(owner_id=7))
    with pytest.raises(NotFoundError):
        await wired.service.rename_session(1, user_id=8, title="改名")


async def test_list_messages_requires_ownership() -> None:
    from app.core.pagination import PaginationParams

    wired = _wired(session=_session(owner_id=7))
    with pytest.raises(NotFoundError):
        await wired.service.list_messages(
            1, user_id=8, pagination=PaginationParams(page=1, page_size=20)
        )
