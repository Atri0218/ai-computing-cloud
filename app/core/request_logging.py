"""请求 ID、系统访问日志与用户行为审计中间件。"""

from __future__ import annotations

import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.core.config import settings
from app.core.logging import get_logger, set_request_id
from app.db.session import get_session_factory
from app.db.uow import UnitOfWork
from app.services.audit_logs import AuditLogService

logger = get_logger("request")
_AUDIT_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _request_module(path: str) -> str:
    prefix = settings.api_v1_prefix.rstrip("/") + "/"
    relative = path[len(prefix) :] if path.startswith(prefix) else path.lstrip("/")
    return relative.split("/", 1)[0].replace("-", "_") or "system"


def _request_action(method: str, route_path: str, module: str) -> str:
    suffix = route_path.rstrip("/").rsplit("/", 1)[-1]
    if suffix in {"login", "logout", "register", "refresh"}:
        return f"auth.{suffix}"
    if suffix == "runs":
        return "agent.run"
    if suffix == "confirm":
        return "agent_action.confirm"
    if suffix == "reject":
        return "agent_action.reject"
    operation = {
        "POST": "create",
        "PUT": "update",
        "PATCH": "update",
        "DELETE": "delete",
    }.get(method, method.lower())
    return f"{module}.{operation}"


def _resource_from_path(route_path: str, module: str) -> tuple[str | None, int | None]:
    parts = [part for part in route_path.strip("/").split("/") if part]
    resource_id = next((int(part) for part in parts if part.isdigit()), None)
    resource_type = parts[-2] if parts and parts[-1].isdigit() and len(parts) > 1 else module
    return resource_type, resource_id


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """生成 request_id，并记录所有请求的系统访问日志。

    对写请求额外写 MySQL 用户审计。审计失败不能改变业务响应，只写系统错误日志。
    """

    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        set_request_id(request_id)
        request.state.request_id = request_id
        started = time.perf_counter()
        response = None
        try:
            response = await call_next(request)
            return response
        finally:
            duration_ms = int((time.perf_counter() - started) * 1000)
            route = request.scope.get("route")
            route_path = getattr(route, "path", request.url.path)
            status_code = response.status_code if response is not None else 500
            event = "request.completed" if status_code < 400 else "request.failed"
            log = logger.info if status_code < 400 else logger.warning
            log(
                "%s %s -> %s (%sms)",
                request.method,
                route_path,
                status_code,
                duration_ms,
                extra={
                    "event": event,
                    "request_id": request_id,
                },
            )
            if response is not None:
                response.headers["X-Request-ID"] = request_id
            if request.method in _AUDIT_METHODS and request.url.path.startswith(
                settings.api_v1_prefix
            ):
                await self._record_audit(
                    request,
                    request_id=request_id,
                    route_path=route_path,
                    status_code=status_code,
                    duration_ms=duration_ms,
                )

    async def _record_audit(
        self,
        request: Request,
        *,
        request_id: str,
        route_path: str,
        status_code: int,
        duration_ms: int,
    ) -> None:
        try:
            factory = get_session_factory()
            async with factory() as session:
                uow = UnitOfWork(session)
                module = _request_module(route_path)
                resource_type, resource_id = _resource_from_path(request.url.path, module)
                forwarded = request.headers.get("X-Forwarded-For", "").split(",", 1)[0].strip()
                client_ip = forwarded or (request.client.host if request.client else None)
                await AuditLogService(uow).record(
                    request_id=request_id,
                    trace_id=getattr(request.state, "trace_id", None),
                    user_id=getattr(request.state, "user_id", None),
                    username=getattr(request.state, "username", None),
                    role=getattr(request.state, "role", None),
                    org_id=getattr(request.state, "org_id", None),
                    module=module,
                    action=_request_action(request.method, route_path, module),
                    resource_type=resource_type,
                    resource_id=resource_id,
                    method=request.method,
                    path=route_path,
                    status_code=status_code,
                    business_code=None,
                    duration_ms=duration_ms,
                    ip_address=client_ip,
                    user_agent=request.headers.get("User-Agent"),
                    summary=f"{request.method} {route_path}",
                    metadata={
                        "query_keys": sorted(request.query_params.keys()),
                        "route": route_path,
                    },
                )
        except Exception as exc:  # noqa: BLE001 审计失败不能破坏已完成的业务响应
            logger.exception(
                "用户行为审计写入失败: %s",
                exc,
                extra={"event": "audit.write_failed", "request_id": request_id},
            )
