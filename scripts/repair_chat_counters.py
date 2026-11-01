"""会话统计列修复脚本：把 t_chat_session 的冗余列重新对齐到消息表实况。

message_count / last_message_at 是冗余统计列，正常由 ChatService._persist_turn
每轮同步。历史上"写路径没有显式提交"那段时间留下的会话会漂移（计数少于行数），
这个脚本按消息表重新算一遍，只在漂移时更新，可重复执行。

用法：
    uv run python scripts/repair_chat_counters.py            # 只报告，不写
    uv run python scripts/repair_chat_counters.py --apply    # 写回
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta

from app.db.session import dispose_engine, get_session_factory, init_engine
from app.models.chat_message import ChatMessage
from app.models.chat_session import ChatSession
from sqlalchemy import func, select

# 应用时钟与数据库时钟的允许偏差（秒）
CLOCK_TOLERANCE = timedelta(seconds=2)


def _close_enough(stored: datetime | None, actual: datetime | None) -> bool:
    if stored is None or actual is None:
        return stored is actual
    return abs(stored - actual) <= CLOCK_TOLERANCE


async def main(*, apply: bool) -> None:
    await init_engine()
    factory = get_session_factory()
    try:
        async with factory() as session:
            rows = (await session.execute(select(ChatSession))).scalars().all()
            drifted = 0
            for chat_session in rows:
                stats = (
                    await session.execute(
                        select(
                            func.count(ChatMessage.id),
                            func.max(ChatMessage.created_at),
                        ).where(ChatMessage.session_id == chat_session.id)
                    )
                ).one()
                count, latest = int(stats[0]), stats[1]
                # 时间戳比对留 2 秒容差：last_message_at 由应用进程时钟写入，
                # created_at 由数据库 NOW() 生成，两台机器同一秒的取整方向不同，
                # 逐秒相等根本做不到，严格按秒比会把每个会话都报成漂移。
                count_ok = chat_session.message_count == count
                latest_ok = _close_enough(chat_session.last_message_at, latest)
                same = count_ok and latest_ok
                flag = "ok " if same else "漂移"
                print(
                    f"[{flag}] id={chat_session.id} title={chat_session.title!r} "
                    f"计数 {chat_session.message_count} -> {count}，"
                    f"最后消息 {chat_session.last_message_at} -> {latest}"
                )
                if same:
                    continue
                drifted += 1
                if apply:
                    chat_session.message_count = count
                    if not latest_ok:
                        chat_session.last_message_at = latest

            if apply and drifted:
                await session.commit()
                print(f"\n已写回 {drifted} 个会话。")
            elif drifted:
                print(f"\n{drifted} 个会话待修复，加 --apply 写回。")
            else:
                print("\n全部一致，无需修复。")
    finally:
        await dispose_engine()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="修复会话冗余统计列")
    parser.add_argument("--apply", action="store_true", help="写回数据库（默认只报告）")
    args = parser.parse_args()
    asyncio.run(main(apply=args.apply))
