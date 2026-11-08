"""Agent 运行主记录 Repository。"""

from __future__ import annotations

from sqlalchemy import select

from app.models.agent_run import AgentRun
from app.repositories.base import BaseRepository


class AgentRunRepository(BaseRepository[AgentRun]):
    model = AgentRun

    async def get_owned(self, run_id: int, user_id: int) -> AgentRun | None:
        stmt = select(AgentRun).where(AgentRun.id == run_id, AgentRun.user_id == user_id)
        return await self._session.scalar(stmt)
