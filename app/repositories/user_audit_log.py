"""用户行为审计 Repository。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from app.models.user_audit_log import UserAuditLog
from app.repositories.base import BaseRepository


class UserAuditLogRepository(BaseRepository[UserAuditLog]):
    model = UserAuditLog
    keyword_fields = ("username", "path", "resource_no", "summary")

    async def search(
        self,
        *,
        user_id: int | None = None,
        module: str | None = None,
        action: str | None = None,
        success: bool | None = None,
        request_id: str | None = None,
        trace_id: str | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        keyword: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[UserAuditLog], int]:
        conditions = self._conditions(
            {
                "user_id": user_id,
                "module": module,
                "action": action,
                "success": success,
                "request_id": request_id,
                "trace_id": trace_id,
            },
            keyword,
        )
        if start_time is not None:
            conditions.append(UserAuditLog.created_at >= start_time)
        if end_time is not None:
            conditions.append(UserAuditLog.created_at <= end_time)
        total = await self._count_where(conditions)
        stmt = select(UserAuditLog)
        if conditions:
            stmt = stmt.where(*conditions)
        stmt = stmt.order_by(UserAuditLog.id.desc()).offset(offset).limit(limit)
        return list((await self._session.scalars(stmt)).all()), total
