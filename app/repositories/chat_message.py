"""对话消息仓储。"""

from __future__ import annotations

from sqlalchemy import select

from app.models.chat_message import ChatMessage
from app.repositories.base import BaseRepository


class ChatMessageRepository(BaseRepository[ChatMessage]):
    """t_chat_message 单表访问。"""

    model = ChatMessage

    async def recent(self, session_id: int, limit: int) -> list[ChatMessage]:
        """取会话最近的 limit 条消息，返回顺序是"旧 → 新"。

        先在 SQL 里按 id 倒序取尾部再在内存里反转：
        记忆窗口与前端首屏要的都是"最近若干条"，直接正序取会把最早的消息带进来。
        定序用 id 而不是 created_at，同一事务写入的一问一答时间戳可能完全相同。
        """
        stmt = (
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.id.desc())
            .limit(limit)
        )
        rows = list(await self._session.scalars(stmt))
        rows.reverse()
        return rows
