"""Agent 编排配置 Repository。"""

from __future__ import annotations

from sqlalchemy import select

from app.models.agent_config import AgentConfig
from app.repositories.base import BaseRepository


class AgentConfigRepository(BaseRepository[AgentConfig]):
    model = AgentConfig

    async def get_by_key(self, agent_key: str) -> AgentConfig | None:
        return await self._session.scalar(
            select(AgentConfig).where(AgentConfig.agent_key == agent_key)
        )
