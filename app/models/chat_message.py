"""对话消息模型 -> t_chat_message。

只落 user / assistant 两种角色：system 提示词固定在代码里（kb_llm.build_system_prompt），
不写进历史。写进去就会在下一轮被当作"助手说过的话"回喂给模型，
模型会把自己上一轮的口径当事实继续往下编。

排序一律用 id 而不是 created_at：一问一答在同一个事务里写入，
DATETIME 精度下两条时间可能完全相同，只有自增 id 能稳定定序。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import JSON, BigInteger, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.chat_session import ChatSession

# 角色码取自 OpenAI 协议的 message.role，换生成服务时不用再做映射
CHAT_ROLES = ("user", "assistant")


class ChatMessage(Base, TimestampMixin):
    """会话里的一条消息。"""

    __tablename__ = "t_chat_message"
    __table_args__ = (
        Index("idx_chat_message_session", "session_id", "id"),
        {"comment": "对话消息表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_chat_session.id", ondelete="CASCADE"),
        nullable=False,
        comment="所属会话 ID",
    )
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="角色: user 提问/assistant 回答"
    )
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="消息正文")
    token_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="估算 token，记忆窗口按它累加",
    )
    citations: Mapped[list[dict] | None] = mapped_column(
        JSON, comment="本轮召回资料的出处快照，换文档版本后仍能对上当时答案"
    )
    llm_model: Mapped[str | None] = mapped_column(
        String(64), comment="assistant 行的生成模型；user 行为空"
    )
    elapsed_ms: Mapped[int | None] = mapped_column(Integer, comment="生成耗时，user 行为空")

    session: Mapped[ChatSession] = relationship(back_populates="messages")
