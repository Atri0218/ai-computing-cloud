"""异步引擎与会话工厂。

生命周期：引擎在 lifespan 中初始化/销毁（见 app/main.py），
会话按请求创建，请求结束由依赖的 finally 关闭。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger("db")

# 延迟创建：模块导入期不建立连接，保证测试可注入不同 DSN
engine: AsyncEngine | None = None
SessionFactory: async_sessionmaker[AsyncSession] | None = None


async def init_engine() -> None:
    """创建引擎，并做一次连通性探测（探测失败只告警，不阻断启动）。

    为什么探测失败不让应用退出：
    1. /docs、/healthz 等不依赖数据库的入口仍应可用，否则“看不到页面”会掩盖真正的问题；
    2. 开发机上数据库晚于后端启动是常态，硬重启会让 --reload 失去意义；
    3. 真正的故障会在首个业务请求时由统一异常处理器返回结构化错误，且启动日志已提前告警。

    需要“数据库不可用则拒绝启动”的强一致场景（如生产严格模式），
    可对 app/core/config.py 增加 DB_CHECK_ON_START 开关再行控制。
    """
    global engine, SessionFactory
    if engine is not None:
        return

    settings = get_settings()
    engine = create_async_engine(
        settings.sqlalchemy_database_uri,
        echo=settings.db_echo,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,  # 连接池中的连接可能被 MySQL wait_timeout 掐断，ping 保证可用
        pool_recycle=1800,  # 30 分钟强制换连接，规避空闲连接被服务端关闭
    )
    SessionFactory = async_sessionmaker(
        bind=engine,
        autoflush=False,  # 关闭自动 flush：异步下隐式 IO 易导致难以定位的 N+1 与死锁
        expire_on_commit=False,  # commit 后仍可读取已加载属性，适配 Pydantic 序列化
    )
    try:
        async with engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 网络层错误可能以 OSError/aiomysql 原生异常冒出，必须全兜住
        logger.warning(
            "数据库连接失败（服务仍会启动，业务接口将返回错误）：%s:%s/%s | %s: %s",
            settings.db_host,
            settings.db_port,
            settings.db_name,
            exc.__class__.__name__,
            exc,
        )
        logger.warning("请确认 MySQL 已启动，或检查 .env 中的 DB_HOST/DB_PORT 等配置")
        return
    logger.info("数据库引擎已初始化: %s", settings.db_name)


async def dispose_engine() -> None:
    """优雅关闭连接池。"""
    global engine, SessionFactory
    if engine is not None:
        await engine.dispose()
        engine = None
        SessionFactory = None
        logger.info("数据库引擎已释放")


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """取会话工厂；未初始化时明确报错，避免 None 扩散。"""
    if SessionFactory is None:
        raise RuntimeError("数据库引擎尚未初始化，请确认 lifespan 已执行 init_engine()")
    return SessionFactory


async def get_session() -> AsyncIterator[AsyncSession]:
    """请求级会话依赖。出现异常立即回滚，避免污染连接池中的连接状态。"""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
