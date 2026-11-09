"""v1 路由聚合。

所有业务路由统一挂 /api/v1 前缀（由 main.py include 时加上），
版本化前缀保证未来 /api/v2 可与 v1 并存，不影响存量前端。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.endpoints import (
    agent_actions,
    agent_platform,
    agent_tools,
    agents,
    alert_reports,
    alerts,
    auth,
    billing,
    chat,
    dashboard,
    devices,
    energy,
    jobs,
    kb,
    logs,
    orgs,
    pools,
    roles,
    users,
)

api_v1_router = APIRouter()

api_v1_router.include_router(auth.router)
api_v1_router.include_router(users.router)
api_v1_router.include_router(orgs.router)
api_v1_router.include_router(roles.router)
api_v1_router.include_router(devices.router)
api_v1_router.include_router(pools.router)
api_v1_router.include_router(jobs.router)
api_v1_router.include_router(energy.router)
api_v1_router.include_router(billing.router)
api_v1_router.include_router(alerts.router)
api_v1_router.include_router(alert_reports.router)
api_v1_router.include_router(dashboard.router)
api_v1_router.include_router(kb.router)
api_v1_router.include_router(chat.router)
api_v1_router.include_router(agent_tools.router)
api_v1_router.include_router(agents.router)
api_v1_router.include_router(agent_actions.router)
api_v1_router.include_router(agent_platform.router)
api_v1_router.include_router(logs.router)
