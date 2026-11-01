"""Alembic 迁移环境（异步 aiomysql + MySQL）。

常用命令：
    uv run alembic revision --autogenerate -m "init schema"
    uv run alembic upgrade head
    uv run alembic downgrade -1
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

# 必须导入模型包：否则 autogenerate 时 Base.metadata 里没有任何表
import app.models  # noqa: F401
from alembic import context
from app.core.config import get_settings
from app.db.base import Base
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

config = context.config
settings = get_settings()

# 关键设计：DSN 直接从应用配置读取，不写进 alembic.ini。
# 原因：URL 做过百分比编码（库名含空格 -> AI%20CLOUD），而 ini 的 configparser 会用 %
# 做插值，导致 "invalid interpolation syntax" 报错；同时避免 DSN 在两处维护。
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """离线模式：只生成 SQL 脚本，不连数据库（DBA 审核场景使用）。"""
    context.configure(
        url=settings.sqlalchemy_database_uri,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """同步回调：由 run_sync 在异步连接上执行。"""
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,  # 检测字段类型变化（如 DECIMAL 精度调整）
        version_table="alembic_version",  # MySQL 8 默认支持 768+ 字节索引，用默认版本表名即可
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """异步模式：用 NullPool，迁移是一次性短任务，没必要占连接池。"""
    connectable = create_async_engine(
        settings.sqlalchemy_database_uri,
        poolclass=pool.NullPool,
        echo=settings.db_echo,
    )
    try:
        async with connectable.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
