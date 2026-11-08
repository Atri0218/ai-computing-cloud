"""知识库检索与问答评估的命令行入口。

判定与报表逻辑都在 ``app/services/kb_eval.py``——页面跑的是同一份代码，题面读的是
同一张 ``t_kb_eval_case``，这里只负责"起引擎、跑一遍、写文件"。命令行出来的数字
和页面上的数字不会各说各话，但要落进评估台账（``t_kb_eval_run``）请走页面：
本脚本只读，不写库、不产生跑批记录，也不接人工评价。

用法：
  uv run python scripts/kb_eval.py                        # 检索 + 生成全跑
  uv run python scripts/kb_eval.py --retrieval-only       # 只测召回，不花生成 token
  uv run python scripts/kb_eval.py --k 8 --k-sweep 3,5,8  # 换 K 值做参数对比

前置：ollama serve 且已 pull bge-m3；MySQL 可用并已 alembic upgrade head；
表里得有题（没有就先跑 scripts/kb_eval_seed.py）；生成段需要 DASHSCOPE_API_KEY。
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from app.core.config import settings
from app.db.session import dispose_engine, get_session_factory, init_engine
from app.db.uow import UnitOfWork
from app.services.kb import KbService
from app.services.kb_eval import (
    DEFAULT_REPORT_PATH,
    evaluate,
    metrics,
    render_report,
)
from app.services.kb_eval_ledger import case_payload


def _write(out: Path, text: str) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")


def _num(value: float | None) -> str:
    """这一轮没有可回答题时指标是 None，打成 —；打成 0.000 会被读成检索全错。"""
    return "—" if value is None else f"{value:.3f}"


async def _run(out: Path, k: int, sweep: list[int], generate: bool) -> dict[str, object]:
    await init_engine()
    try:
        # 与接口同样的取数路径：一个只读会话跑完全部题
        async with get_session_factory()() as session:
            uow = UnitOfWork(session)
            cases = await uow.kb_eval_cases.list_ordered()
            if not cases:
                raise SystemExit(
                    "评估用例表是空的，没有题可跑；先执行 uv run python scripts/kb_eval_seed.py"
                )
            payloads = [case_payload(case) for case in cases]
            print(
                f"问题集 {len(payloads)} 题（来自 t_kb_eval_case），K={k}，对比 K={sweep}，"
                f"生成段{'跳过' if not generate else f'走 {settings.llm_model}'}"
            )

            async def report_progress(done: int, total: int, row: dict[str, object]) -> None:
                rank = row["first_rank"]
                print(
                    f"[{done}/{total}] {row['id']} 命中={'是' if row['hit'] else '否'} "
                    f"首个命中第 {rank if rank else '—'} 名 用 {row['elapsed_ms']} ms"
                )

            stats, rows = await evaluate(
                KbService(uow),
                payloads,
                k=k,
                sweep=sweep,
                generate=generate,
                on_row=report_progress,
            )
        report = render_report(stats, rows, k=k, sweep=sweep, generate=generate)
        await asyncio.to_thread(_write, out, report)
        summary = metrics(rows, k=k, sweep=sweep)
        print(
            f"检索命中率 {summary['hits']}/{summary['answerable_total']}，"
            f"MRR@{k} {_num(summary['mrr'])}，P@{k} {_num(summary['precision'])}，"
            f"分项覆盖 {_num(summary['part_score'])}；报表已写入 {out}"
        )
        return summary
    finally:
        await dispose_engine()


def main() -> int:
    parser = argparse.ArgumentParser(description="知识库检索与问答评估")
    parser.add_argument("--out", type=Path, default=DEFAULT_REPORT_PATH)
    parser.add_argument(
        "--k", type=int, default=settings.kb_top_k, help=f"检索条数（默认 {settings.kb_top_k}）"
    )
    parser.add_argument("--k-sweep", default="3,5,10", help="参数对比用的 K 列表，逗号分隔")
    parser.add_argument(
        "--retrieval-only", action="store_true", help="只测召回，不调生成模型（省 token）"
    )
    args = parser.parse_args()

    if not 1 <= args.k <= settings.kb_max_top_k:
        raise SystemExit(f"--k 需在 1..{settings.kb_max_top_k} 之间")
    sweep = sorted({int(part) for part in args.k_sweep.split(",") if part.strip()})
    asyncio.run(_run(args.out, args.k, sweep, not args.retrieval_only))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
