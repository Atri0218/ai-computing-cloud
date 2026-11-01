"""数据库自检脚本：确认库、表、迁移版本、种子数据是否就绪。

用法：uv run python scripts/check_db.py
只读，不写任何数据。
"""

from __future__ import annotations

import asyncio

from app.core.config import get_settings
from app.db.session import dispose_engine, init_engine
from sqlalchemy import text

# 业务表清单（11 张，来自 app/models/）
BUSINESS_TABLES = (
    "t_alert",
    "t_billing_order",
    "t_chat_message",
    "t_chat_session",
    "t_compute_job",
    "t_device",
    "t_device_metric",
    "t_energy_metric",
    "t_kb_document",
    "t_resource_pool",
    "t_user",
)


async def main() -> None:
    settings = get_settings()
    print(f"目标 DSN: {settings.sqlalchemy_database_uri}")
    await init_engine()
    try:
        from app.db.session import get_session_factory

        factory = get_session_factory()
        async with factory() as session:
            db_name = (await session.execute(text("SELECT DATABASE()"))).scalar_one()
            version = (await session.execute(text("SELECT VERSION()"))).scalar_one()
            print(f"连接成功: database={db_name}  mysql={version}")

            rows = (await session.execute(text("SHOW TABLES"))).scalars().all()
            tables = sorted(rows)
            print(f"共 {len(tables)} 张表: {', '.join(tables)}")

            missing = [name for name in BUSINESS_TABLES if name not in tables]
            if missing:
                print(f"[缺失] 业务表未创建: {missing} -> 先执行 uv run alembic upgrade head")
            else:
                print(f"[OK] {len(BUSINESS_TABLES)} 张业务表全部存在")

            counts: dict[str, int] = {}
            for name in BUSINESS_TABLES:
                if name in tables:
                    counts[name] = int(
                        (await session.execute(text(f"SELECT COUNT(*) FROM {name}"))).scalar_one()
                    )
            print("各表行数:", counts)

            users = (
                await session.execute(text("SELECT username, role, status FROM t_user ORDER BY id"))
            ).all()
            print("用户:", users)

            version_row = (
                await session.execute(text("SELECT version_num FROM alembic_version"))
            ).one_or_none()
            print(f"迁移版本: {version_row[0] if version_row else '（无记录，未执行迁移）'}")
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
