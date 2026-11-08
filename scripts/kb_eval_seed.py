"""把 eval/检索评估集.json 灌进 t_kb_eval_case。

迁移只建表不带数据是有意的：题目以后由页面改，仓库里这份 JSON 只是出厂初始值。
把十道题写死进一次 alembic upgrade，等于让每个新环境都被迫接受同一份题面，
之后管理员在页面上的修改随时可能被下一次迁移盖掉。所以种题走这条能反复执行的路。

用法：
  uv run python scripts/kb_eval_seed.py                # 只补表里缺的题号
  uv run python scripts/kb_eval_seed.py --set 别的.json # 换一份题集
  uv run python scripts/kb_eval_seed.py --dry-run       # 只看会补哪几题

前置：MySQL 可用并已 alembic upgrade head。不调嵌入服务、不花 token。

已有题号一律不动——改题面请用页面 PUT /kb/eval/cases/{id}，或直接改 JSON 之后
删掉那道题再重跑本脚本。已经跑完的历史结果按题号引用，不会因为这里跳过而改变。
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from app.db.session import dispose_engine, get_session_factory, init_engine
from app.db.uow import UnitOfWork
from app.schemas.kb import KbEvalCaseIn
from app.services.kb_eval import DEFAULT_SET_PATH, load_question_set
from app.services.kb_eval_ledger import KbEvalLedgerService


def _cases(data: dict) -> list[KbEvalCaseIn]:
    """JSON 的题面 → 入参模型。走 KbEvalCaseIn 是为了让校验规则只有一套：
    题号字面量、关键词长度、可回答题必须有关键词，脚本和页面判的必须是同一件事。
    """
    return [
        KbEvalCaseIn(
            case_no=item["id"],
            kind=item.get("kind", "direct"),
            question=item["question"],
            expected_knowledge=item.get("expected_knowledge"),
            expect_keywords=item.get("expect_keywords") or [],
            expect_mode=item.get("expect_mode", "any"),
            expect_parts=item.get("expect_parts") or None,
            review_note=item.get("review_note"),
        )
        for item in data["questions"]
    ]


async def _run(set_path: Path, dry_run: bool) -> int:
    data = load_question_set(set_path)
    cases = _cases(data)
    await init_engine()
    try:
        async with get_session_factory()() as session:
            uow = UnitOfWork(session)
            ledger = KbEvalLedgerService(uow)
            existing = {case.case_no for case in await uow.kb_eval_cases.list_ordered()}
            for case in cases:
                mark = "已有" if case.case_no in existing else "新增"
                print(f"[{mark}] {case.case_no} {case.question[:34]}")
            if dry_run:
                await session.rollback()
                print("（dry-run，未写库）")
                return 0
            result = await ledger.seed_cases(cases)
    finally:
        await dispose_engine()
    print(
        f"种题结束：新增 {result['created']} 道，跳过 {result['skipped']} 道"
        f"（跳过的是表里已有题号的，页面上的改动不会被盖掉）"
    )
    if not result["created"]:
        print("表里的题面已是这份 JSON 的超集或完全一致，无需改动。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="评估用例种子导入")
    parser.add_argument("--set", dest="set_path", type=Path, default=DEFAULT_SET_PATH)
    parser.add_argument("--dry-run", action="store_true", help="只报告将补哪几题，不写库")
    args = parser.parse_args()
    return asyncio.run(_run(args.set_path, args.dry_run))


if __name__ == "__main__":
    raise SystemExit(main())
