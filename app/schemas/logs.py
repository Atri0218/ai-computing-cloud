"""日志中心 Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from app.schemas.common import ORMModel


class AuditLogOut(ORMModel):
    id: int
    request_id: str
    trace_id: str | None = None
    user_id: int | None = None
    username: str | None = None
    role: str | None = None
    org_id: int | None = None
    module: str
    action: str
    resource_type: str | None = None
    resource_id: int | None = None
    resource_no: str | None = None
    method: str
    path: str
    status_code: int
    business_code: int | None = None
    success: bool
    duration_ms: int
    ip_address: str | None = None
    user_agent: str | None = None
    summary: str
    before_data: dict[str, Any] | None = None
    after_data: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = Field(
        default=None,
        validation_alias="metadata_json",
        serialization_alias="metadata",
    )
    created_at: datetime


class SystemLogOut(ORMModel):
    timestamp: str
    level: str
    event: str | None = None
    component: str | None = None
    logger: str
    message: str
    request_id: str | None = None
    module: str | None = None
    line: int | None = None
    exception: str | None = None
