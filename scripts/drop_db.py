"""删除指定数据库（一次性维护脚本，慎用）。

用法：
    uv run python scripts/drop_db.py "<库名>"           # 交互确认
    uv run python scripts.drop_db.py "<库名>" --yes    # 跳过确认（CI/脚本用）

保护：拒绝删除 .env 里配置的当前库，避免误删正在使用的库。
"""

from __future__ import annotations

import argparse
import sys

import pymysql
from app.core.config import get_settings


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="删除指定 MySQL 数据库")
    parser.add_argument("db_name", help="要删除的库名")
    parser.add_argument("--yes", action="store_true", help="跳过交互确认")
    args = parser.parse_args(argv)

    target = args.db_name.strip()
    if not target:
        raise SystemExit("库名不能为空")

    settings = get_settings()
    if target.lower() == settings.db_name.lower():
        host = f"{settings.db_host}:{settings.db_port}"
        raise SystemExit(f"拒绝删除：{target} 是当前配置使用的库（{host}）")

    if not args.yes:
        answer = input(f'确认删除数据库 "{target}"？此操作不可恢复，输入 yes 继续: ')
        if answer.strip().lower() != "yes":
            raise SystemExit("已取消")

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
                "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = %s", (target,)
            )
            table_count = cur.fetchone()[0]
            cur.execute(f"DROP DATABASE IF EXISTS `{target}`")
        conn.commit()
        print(f'已删除 "{target}"（原有 {table_count} 张表）')
    finally:
        conn.close()


if __name__ == "__main__":
    main(sys.argv[1:])
