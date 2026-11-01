"""对话会话模型 -> t_chat_session。

会话是"一个人的"，不是"一个角色的"：user_id 是唯一归属口径，
列表与详情都按它过滤，别人的会话一律按不存在处理（见 ChatService 的取回校验）。

message_count / last_message_at 是冗余统计列：会话列表要按最近活跃排序并展示条数，
每次都 JOIN 消息表 COUNT 一遍，列表页会随历史线性变慢。
冗余列只在写消息的那一个事务里同步更新，不存在第二个写入口，因此不会漂移。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.chat_message import ChatMessage


class ChatSession(Base, TimestampMixin):
    """一条对话会话：一个标题 + 一串有序消息。"""

    __tablename__ = "t_chat_session"
    __table_args__ = (
        Index("idx_chat_session_user_last", "user_id", "last_message_at"),
        {"comment": "对话会话表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_user.id", ondelete="CASCADE"),
        nullable=False,
        comment="归属用户 ID（会话不共享、不转让）",
    )
    title: Mapped[str] = mapped_column(
        String(255), nullable=False, default="新会话", comment="会话标题，默认取首个提问"
    )
    message_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="消息条数（含问答双方）"
    )
    last_message_at: Mapped[datetime | None] = mapped_column(
        DateTime, comment="最后一条消息时间，会话列表按它倒序"
    )
    llm_model: Mapped[str | None] = mapped_column(
        String(64), comment="本会话使用的生成模型，换模型后便于定位答案差异"
    )

    # 关系只在这里声明一侧：消息侧用 session_id 直接查，避免列表页把整串历史捞进内存
    messages: Mapped[list[ChatMessage]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ChatMessage.id",
    )

    @property
    def turn_count(self) -> int:
        """完整轮次数：一问一答算一轮。"""
        return self.message_count // 2
