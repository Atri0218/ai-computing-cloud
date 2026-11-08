"""Agent 动作 Repository。"""

from __future__ import annotations

from sqlalchemy import select

from app.models.agent_action import AgentAction
from app.repositories.base import BaseRepository


class AgentActionRepository(BaseRepository[AgentAction]):
    model = AgentAction

    async def get_owned(self, action_id: int, user_id: int) -> AgentAction | None:
        stmt = select(AgentAction).where(
            AgentAction.id == action_id,
            AgentAction.requested_by == user_id,
        )
        return await self._session.scalar(stmt)

    async def find_pending(
        self,
        *,
        requested_by: int,
        action_type: str,
        target_ref: str,
    ) -> AgentAction | None:
        stmt = (
            select(AgentAction)
            .where(
                AgentAction.requested_by == requested_by,
                AgentAction.action_type == action_type,
                AgentAction.target_ref == target_ref,
                AgentAction.status == "pending_confirmation",
            )
            .order_by(AgentAction.id.desc())
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def list_pending_for_trace(self, trace_id: str) -> list[AgentAction]:
        stmt = (
            select(AgentAction)
            .where(
                AgentAction.trace_id == trace_id,
                AgentAction.status == "pending_confirmation",
            )
            .order_by(AgentAction.id)
        )
        return list((await self._session.scalars(stmt)).all())
