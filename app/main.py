"""FastAPI 应用入口。

启动：uv run uvicorn app.main:app --reload
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_v1_router
from app.core.config import Environment, get_settings
from app.core.exception_handlers import register_exception_handlers
from app.core.logging import get_logger, setup_logging
from app.core.request_logging import RequestLoggingMiddleware
from app.core.response import UnifiedApiRoute
from app.db.session import dispose_engine, init_engine
from app.tasks.job_scheduler import start_scheduler_loop, stop_scheduler_loop
from app.tasks.kb_eval_runner import reconcile_on_startup

settings = get_settings()
logger = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """应用生命周期：启动时建引擎并探活，关闭时释放连接池。

    为什么不在模块级创建引擎：
    1. 事件循环在 import 期尚未创建，容易出现“绑定到另一个 loop”的隐患；
    2. 测试可用不同 DSN 重建引擎，互不干扰；
    3. 启动即探测数据库连通性，配置错误在第一秒暴露，而不是等到第一个请求。
    """
    setup_logging(settings.log_level)
    await init_engine()
    await reconcile_on_startup()
    scheduler = start_scheduler_loop()
    logger.info("%s 启动完成，环境=%s", settings.app_name, settings.app_env.value)
    try:
        yield
    finally:
        await stop_scheduler_loop(scheduler)
        await dispose_engine()
        logger.info("应用已关闭")


def create_app() -> FastAPI:
    """应用工厂：便于测试用不同配置创建实例。"""
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="算力可视、资源高效、能效可控、服务可计的算力中心运营平台",
        lifespan=lifespan,
        # 生产环境关闭交互式文档，收敛攻击面
        docs_url=None if settings.is_prod else "/docs",
        redoc_url=None if settings.is_prod else "/redoc",
        openapi_url=None if settings.is_prod else "/openapi.json",
    )

    # 统一响应结构：所有成功响应自动包装成 {code, message, data}
    app.router.route_class = UnifiedApiRoute

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestLoggingMiddleware)

    register_exception_handlers(app)
    app.include_router(api_v1_router, prefix=settings.api_v1_prefix)

    @app.get("/healthz", tags=["运维"], summary="健康检查")
    async def healthz() -> dict[str, str]:
        """K8s 探针用：不查库，避免数据库抖动导致 Pod 被误重启。"""
        return {"status": "ok", "env": settings.app_env.value, "version": settings.app_version}

    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover - 仅本地调试用
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.app_env == Environment.DEV,
    )
