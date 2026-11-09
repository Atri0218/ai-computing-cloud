"""用户行为审计与系统 JSON 日志查询。"""

from __future__ import annotations

import json
from collections import deque
from datetime import datetime
from typing import Any

from app.core.config import BASE_DIR
from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.models.user_audit_log import UserAuditLog
from app.schemas.common import Page
from app.schemas.logs import AuditLogOut, SystemLogOut

SYSTEM_LOG_PATH = BASE_DIR / "logs" / "app.jsonl"


class AuditLogService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def record(
        self,
        *,
        request_id: str,
        user_id: int | None,
        username: str | None,
        role: str | None,
        org_id: int | None,
        module: str,
        action: str,
        method: str,
        path: str,
        status_code: int,
        business_code: int | None,
        duration_ms: int,
        ip_address: str | None,
        user_agent: str | None,
        trace_id: str | None = None,
        resource_type: str | None = None,
        resource_id: int | None = None,
        resource_no: str | None = None,
        summary: str | None = None,
        before_data: dict[str, Any] | None = None,
        after_data: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> UserAuditLog:
        row = await self._uow.user_audit_logs.add(
            UserAuditLog(
                request_id=request_id,
                trace_id=trace_id,
                user_id=user_id,
                username=username,
                role=role,
                org_id=org_id,
                module=module,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                resource_no=resource_no,
                method=method,
                path=path,
                status_code=status_code,
                business_code=business_code,
                success=200 <= status_code < 400,
                duration_ms=duration_ms,
                ip_address=ip_address,
                user_agent=(user_agent or "")[:512] or None,
                summary=(summary or f"{method} {path}")[:512],
                before_data=before_data,
                after_data=after_data,
                metadata_json=metadata,
            )
        )
        await self._uow.commit()
        return row

    async def list_logs(
        self,
        pagination: PaginationParams,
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
    ) -> Page[AuditLogOut]:
        rows, total = await self._uow.user_audit_logs.search(
            user_id=user_id,
            module=module,
            action=action,
            success=success,
            request_id=request_id,
            trace_id=trace_id,
            start_time=start_time,
            end_time=end_time,
            keyword=keyword,
            offset=pagination.offset,
            limit=pagination.page_size,
        )
        return Page[AuditLogOut](
            items=[AuditLogOut.model_validate(row) for row in rows],
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )


class SystemLogService:
    """读取轮转 JSON 日志文件；只保留最近一段，避免日志中心把内存打满。"""

    def list_logs(
        self,
        *,
        level: str | None = None,
        event: str | None = None,
        keyword: str | None = None,
        request_id: str | None = None,
        limit: int = 100,
    ) -> list[SystemLogOut]:
        if not SYSTEM_LOG_PATH.exists():
            return []
        with SYSTEM_LOG_PATH.open("r", encoding="utf-8") as handle:
            lines = deque(handle, maxlen=max(limit * 20, 1000))
        result: list[SystemLogOut] = []
        needle = (keyword or "").lower()
        for line in reversed(lines):
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if level and str(payload.get("level", "")).upper() != level.upper():
                continue
            if event and event not in str(payload.get("event", "")):
                continue
            if request_id and payload.get("request_id") != request_id:
                continue
            haystack = " ".join(str(payload.get(key, "")) for key in ("message", "logger", "event"))
            if needle and needle not in haystack.lower():
                continue
            result.append(SystemLogOut.model_validate(payload))
            if len(result) >= limit:
                break
        return result
