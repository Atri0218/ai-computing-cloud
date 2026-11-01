"""一次性建库脚本：在本地 MySQL 创建项目数据库（默认 `AI CLOUD`，utf8mb4）。

用法：uv run python scripts/create_db.py
需先在本机 MySQL 中准备好与 .env.dev 一致的账号密码。
"""

from __future__ import annotations

import pymysql
from app.core.config import get_settings


def main() -> None:
    settings = get_settings()
    conn = pymysql.connect(
        host=settings.db_host,
        port=settings.db_port,
        user=settings.db_user,
        password=settings.db_password,
        charset="utf8mb4",
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{settings.db_name}` "
                "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
            cur.execute("SHOW DATABASES")
            print("databases:", [row[0] for row in cur.fetchall()])
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
