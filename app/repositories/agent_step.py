"""Agent 执行步骤 Repository。"""

from __future__ import annotations

from sqlalchemy import select

from app.models.agent_step import AgentStep
from app.repositories.base import BaseRepository


class AgentStepRepository(BaseRepository[AgentStep]):
    model = AgentStep

    async def list_for_run(self, run_id: int) -> list[AgentStep]:
        stmt = select(AgentStep).where(AgentStep.run_id == run_id).order_by(AgentStep.seq)
        return list(await self._session.scalars(stmt))
