"""一次性种子脚本：创建本地管理员 admin（用于联调/演示）。

口令默认随机生成并只打印一次；如需固定口令，在 .env 里设置 SEED_ADMIN_PASSWORD。

用法：uv run python scripts/seed_user.py
"""

from __future__ import annotations

import asyncio
import os
import secrets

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
                password = os.getenv("SEED_ADMIN_PASSWORD") or secrets.token_urlsafe(16)
                user = await service.create_user(
                    UserCreate(
                        username="admin",
                        password=password,
                        real_name="平台管理员",
                        role="admin",
                        status="enabled",
                    )
                )
                print(f"created: id={user.id} username={user.username} role={user.role}")
                if os.getenv("SEED_ADMIN_PASSWORD") is None:
                    print(f"admin password (generated once): {password}")
                    print("save it now; set SEED_ADMIN_PASSWORD in .env to make it fixed.")
            await uow.commit()
    finally:
        # 必须显式 dispose：aiomysql 的清理协程若在事件循环关闭后才跑，
        # 在 Windows 上会报 "Event loop is closed"
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
