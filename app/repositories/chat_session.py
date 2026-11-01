"""对话会话仓储：所有读取都带 user_id，越权行在 SQL 层就取不到。"""

from __future__ import annotations

from sqlalchemy import func, select

from app.models.chat_session import ChatSession
from app.repositories.base import BaseRepository


class ChatSessionRepository(BaseRepository[ChatSession]):
    """t_chat_session 单表访问。归属判断写在查询条件里，不靠 Service 事后比对。"""

    model = ChatSession

    async def paginate_owned(
        self, user_id: int, *, offset: int, limit: int
    ) -> tuple[list[ChatSession], int]:
        """按归属用户分页取会话，最近活跃在前。

        排序用 COALESCE(last_message_at, created_at)：新建但还没说过话的会话
        last_message_at 为空，MySQL 的 DESC 会把 NULL 排到最后，
        用户刚点"新建会话"却发现它沉在列表底部。
        """
        activity = func.coalesce(ChatSession.last_message_at, ChatSession.created_at)
        total = int(
            await self._session.scalar(
                select(func.count()).select_from(ChatSession).where(ChatSession.user_id == user_id)
            )
            or 0
        )
        rows = await self._session.scalars(
            select(ChatSession)
            .where(ChatSession.user_id == user_id)
            .order_by(activity.desc(), ChatSession.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(rows), total

    async def get_owned(self, session_id: int, user_id: int) -> ChatSession | None:
        """取回属于自己的会话；别人的会话返回 None，由 Service 统一按"不存在"处理。

        比"取回来再 assert_owner"更严：SQL 里就限定 user_id，
        不会出现先把他人会话加载进 Session 身份地图、再忘记校验就返回的路径。
        """
        stmt = select(ChatSession).where(
            ChatSession.id == session_id, ChatSession.user_id == user_id
        )
        return await self._session.scalar(stmt)
