"""一次性种子脚本：创建默认管理员 admin / Admin@123（用于本地联调）。

用法：uv run python scripts/seed_user.py
"""

from __future__ import annotations

import asyncio

from app.db.session import dispose_engine, get_session_factory, init_engine
from app.db.uow import UnitOfWork
from app.schemas.user import UserCreate
from app.services.user import UserService


async def main() -> None:
    await init_engine()
    factory = get_session_factory()
    try:
        async with factory() as session:
            uow = UnitOfWork(session)
            service = UserService(uow)
            existing = await uow.users.get_by_username("admin")
            if existing is not None:
                print("admin already exists, skipped")
            else:
                user = await service.create_user(
                    UserCreate(
                        username="admin",
                        password="Admin@123",
                        real_name="平台管理员",
                        role="admin",
                        status="enabled",
                    )
                )
                print(f"created: id={user.id} username={user.username} role={user.role}")
            await uow.commit()
    finally:
        # 必须显式 dispose：aiomysql 的清理协程若在事件循环关闭后才跑，
        # 在 Windows 上会报 "Event loop is closed"
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
