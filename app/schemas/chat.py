"""对话助手接口 Schema：会话、消息、提问。

提问入参复用知识库的检索口径（top_k / document_id），因为每一轮都会检索；
出参把"这轮写进去的两条消息"原样返回，前端不必再发一次列表请求去补齐气泡。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from app.core.config import settings
from app.schemas.common import AppBaseModel, ORMModel


class ChatCitation(AppBaseModel):
    """一条出处快照：答案里的 [编号] 就按这里的 ref_no 对回原文。

    存 JSON 而不是外键关联表：换文档版本或删掉源文档后，
    当时的答案仍要能解释自己是怎么来的，所以存"当时看到的值"而不是引用。
    """

    ref_no: int
    chunk_id: str
    document_id: int
    document_name: str | None = None
    chunk_index: int | None = None
    page_no: int | None = None
    section_title: str | None = None
    similarity: float | None = None
    keyword_score: float | None = None
    vector_rank: int | None = None
    keyword_rank: int | None = None
    rrf_score: float | None = None


class ChatSessionOut(ORMModel):
    id: int
    title: str
    message_count: int
    turn_count: int = Field(description="完整轮次，一问一答算一轮")
    last_message_at: datetime | None = None
    llm_model: str | None = None
    created_at: datetime


class ChatSessionCreateIn(AppBaseModel):
    title: str | None = Field(
        default=None, max_length=255, description="会话标题，缺省在首个提问时取问题前缀"
    )


class ChatSessionRenameIn(AppBaseModel):
    title: str = Field(min_length=1, max_length=255, description="新的会话标题")


class ChatMessageOut(ORMModel):
    id: int
    session_id: int
    role: str = Field(description="user 提问 / assistant 回答")
    content: str
    token_count: int
    citations: list[ChatCitation] | None = None
    llm_model: str | None = None
    elapsed_ms: int | None = None
    created_at: datetime


class ChatAskIn(AppBaseModel):
    """一轮提问。会话 ID 走路径，不给请求体，避免把答案写进别人的会话。"""

    question: str = Field(min_length=1, max_length=2000, description="本轮问题")
    top_k: int = Field(
        default=settings.kb_top_k,
        ge=1,
        le=settings.kb_max_top_k,
        description="本轮检索的资料条数",
    )
    document_id: int | None = Field(default=None, ge=1, description="限定在某篇文档内检索")


class ChatAnswerOut(AppBaseModel):
    """一轮完整回答：提问行与回答行一起返回。"""

    session_id: int
    question: ChatMessageOut
    answer: ChatMessageOut
    history_kept: int = Field(description="本轮实际回喂的历史消息条数（token 预算截断后）")
    history_dropped: int = Field(description="因超出记忆窗口而未送入模型的历史消息条数")
