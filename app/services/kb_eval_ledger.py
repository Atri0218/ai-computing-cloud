"""评估台账服务：用例、跑批记录、人工评价与两次运行的对比。

``app/services/kb_eval.py`` 只会"跑一题、算指标、渲染报表"，它不认识数据库。
把题目、结果、评价放进表里的一切都在这里，理由有三条：

1. **用例是活的，结果是死的**。题面与关键词可以在页面上改，但已经跑完的那些题必须
   带着改动当时的快照，否则"改一个关键词让上周的命中率变高"这种 bug 查不出来；
2. **人工评价要有地方落**。报表里"有依据的回答比例"原本永远写着"待人工填写"，
   因为没有一个可写的行。评价落在逐题行上，指标与报表随后用同一套函数重算，
   数字不会因为换了入口而分叉；
3. **对比要有第三处真相**。进程内的任务表重启即清空，两次运行必须各自能从表里
   把自己的那一份快照交出来，对比才是比数据而不是比记忆。

事务边界与平台其余服务一致：每个写方法自己 ``commit``，不留到请求收尾。
跑批的逐题落库用的是后台任务自己的会话，与发起请求的那一次完全不同一条连接。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.logging import get_logger
from app.db.uow import UnitOfWork
from app.exceptions import (
    BusinessValidationError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.models.kb_eval_case import KbEvalCase
from app.models.kb_eval_run import KbEvalRun
from app.models.kb_eval_run_item import KbEvalRunItem
from app.schemas.kb import (
    KbEvalCaseIn,
    KbEvalCaseOut,
    KbEvalCompareOut,
    KbEvalCompareRowOut,
    KbEvalReviewIn,
    KbEvalRowOut,
    KbEvalRunBriefOut,
    KbEvalRunOut,
)
from app.services.kb import KbService
from app.services.kb_eval import (
    DEFAULT_REPORT_PATH,
    evaluate,
    first_rank,
    full_rank,
    metrics,
    part_score_at,
    render_report,
)

logger = get_logger("kb_eval_ledger")

_SEED_HINT = "uv run python scripts/kb_eval_seed.py"


def case_payload(case: KbEvalCase) -> dict[str, Any]:
    """把一条用例摊成 evaluate() 认得的题面字典。

    键名用 ``id`` 而不是 ``case_no``：报表、行号、结果表里的题号都从这一个键来，
    改一处映射会让三处跟着漂。
    """
    return {
        "id": case.case_no,
        "kind": case.kind,
        "question": case.question,
        "expected_knowledge": case.expected_knowledge,
        "expect_keywords": list(case.expect_keywords),
        "expect_mode": case.expect_mode,
        "expect_parts": [list(part) for part in (case.expect_parts or [])] or None,
        "review_note": case.review_note,
    }


def _write_report(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


class KbEvalLedgerService:
    """评估台账的用例读写、跑批落库、评价回填与运行对比。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    # ------------------------------ 用例 ------------------------------
    async def list_cases(
        self, *, kind: str | None = None, keyword: str | None = None
    ) -> list[KbEvalCaseOut]:
        rows = await self._uow.kb_eval_cases.list_all(
            filters={"kind": kind}, keyword=keyword, order_by="id"
        )
        return [KbEvalCaseOut.model_validate(row) for row in rows]

    async def create_case(self, payload: KbEvalCaseIn) -> KbEvalCaseOut:
        if await self._uow.kb_eval_cases.get_by_case_no(payload.case_no) is not None:
            raise ConflictError(f"题号 {payload.case_no} 已经存在，请换一个或去改那道题")
        case = KbEvalCase(**payload.model_dump())
        case = await self._uow.kb_eval_cases.add(case)
        await self._uow.commit()
        return KbEvalCaseOut.model_validate(case)

    async def update_case(self, case_id: int, payload: KbEvalCaseIn) -> KbEvalCaseOut:
        """整体替换一道题。题号不可改：它是报表与对比指代这道题的唯一键。"""
        case = await self._uow.kb_eval_cases.get_or_raise(case_id, "评估用例")
        if payload.case_no != case.case_no:
            raise BusinessValidationError(
                f"题号不可修改（{case.case_no} → {payload.case_no}）：历史结果与报表都按题号"
                "指代这道题，改号会让它的成绩归属到另一道题上。"
                "确实要换号，请新建一条并删除旧的。"
            )
        values = payload.model_dump(exclude={"case_no"})
        if values.get("expect_parts") is None and case.expect_parts:
            # 用例管理页的表单表达不了分项判定，它交上来的 expect_parts 恒为空。
            # 照单全收会把种子写进库的分项悄悄抹掉，之后这道题的分项覆盖率永远算出 0，
            # 而页面上看不出任何异常。页面要清分项只能删题重建；补上表单后这段特判就该删。
            values.pop("expect_parts")
        for field, value in values.items():
            setattr(case, field, value)
        case = await self._uow.kb_eval_cases.add(case)
        await self._uow.commit()
        return KbEvalCaseOut.model_validate(case)

    async def delete_case(self, case_id: int) -> dict[str, Any]:
        """删一道题。已经跑过的结果不会跟着消失——那是历史，不是这道题的附件。"""
        case = await self._uow.kb_eval_cases.get_or_raise(case_id, "评估用例")
        case_no = case.case_no
        await self._uow.kb_eval_cases.delete(case)
        await self._uow.commit()
        logger.info("评估用例 %s（%s）已删除，历次结果保留", case_id, case_no)
        return {"deleted": case_id, "case_no": case_no}

    async def seed_cases(self, cases: Sequence[KbEvalCaseIn]) -> dict[str, int]:
        """按题号幂等补种：已有的一律不动，只补缺的那个号。

        不动已有的是有意的——管理员在页面上改过的题干、调过的关键词是劳动成果，
        重跑一次种子脚本就盖掉，等于把线上唯一的题面真相换回仓库里那份初始文件。
        """
        created = 0
        skipped = 0
        for payload in cases:
            if await self._uow.kb_eval_cases.get_by_case_no(payload.case_no) is not None:
                skipped += 1
                continue
            await self._uow.kb_eval_cases.add(KbEvalCase(**payload.model_dump()))
            created += 1
        if created:
            await self._uow.commit()
        return {"created": created, "skipped": skipped}

    # ------------------------------ 跑批 ------------------------------
    async def prepare_run(
        self,
        *,
        k: int,
        k_sweep: Sequence[int],
        generate: bool,
        write_file: bool,
        user_id: int | None = None,
    ) -> tuple[KbEvalRun, list[dict[str, Any]]]:
        """登记一次跑批并把题面交出去。空表在这里就拒绝，不留一个必失败的任务挂着。"""
        cases = await self._uow.kb_eval_cases.list_ordered()
        if not cases:
            raise ServiceUnavailableError(
                f"评估用例表是空的，没有题可跑；先执行 {_SEED_HINT} 把初始问题集灌进表里"
            )
        payloads = [case_payload(case) for case in cases]
        run = KbEvalRun(
            run_no=uuid.uuid4().hex[:12],
            status="running",
            k=k,
            k_sweep=list(k_sweep),
            generate=generate,
            write_file=write_file,
            total=len(payloads),
            done=0,
            current_case_no=payloads[0]["id"],
            created_by=user_id,
        )
        run = await self._uow.kb_eval_runs.add(run)
        await self._uow.commit()
        logger.info(
            "评估 %s 已登记：%s 题，K=%s，生成段=%s，写文件=%s",
            run.run_no,
            run.total,
            run.k,
            "跑" if generate else "跳过",
            write_file,
        )
        return run, payloads

    async def get_run_row(self, run_no: str) -> KbEvalRun | None:
        return await self._uow.kb_eval_runs.get_by_run_no(run_no)

    async def run_batch(
        self, run: KbEvalRun, payloads: Sequence[dict[str, Any]], service: KbService
    ) -> None:
        """后台执行体：逐题落库，收尾写指标与报表。任何异常都收进表里，不外抛。

        一次跑批一条会话，进度跟着每题的写入一起提交：崩在中途时已经跑完的题留在表里，
        ``current_case_no`` 说得出它死在哪一题上——那正是"要不要重跑"的判断依据。
        """
        rows: list[dict[str, Any]] = []
        stats: dict[str, Any] = {}
        try:

            async def on_row(done: int, total: int, row: dict[str, Any]) -> None:
                rows.append(row)
                await self._persist_item(
                    run, row, done=done, next_case_no=_nth_case_no(payloads, done)
                )

            stats, _ = await evaluate(
                service,
                payloads,
                k=run.k,
                sweep=run.k_sweep,
                generate=run.generate,
                on_row=on_row,
            )
            summary = metrics(rows, k=run.k, sweep=run.k_sweep)
            report = render_report(
                stats,
                rows,
                k=run.k,
                sweep=run.k_sweep,
                generate=run.generate,
                ran_at=run.created_at,
            )
            report_path: str | None = None
            if run.write_file:
                # 写盘是同步 IO，丢进线程：报表跑在事件循环里，卡住的是同刻排队的全部请求
                await asyncio.to_thread(_write_report, DEFAULT_REPORT_PATH, report)
                report_path = str(DEFAULT_REPORT_PATH)
            await self._finish_run(
                run,
                status="succeeded",
                stats=stats,
                summary=summary,
                report=report,
                report_path=report_path,
            )
            logger.info(
                "评估 %s 完成：命中 %s/%s，未覆盖题拒答 %s/%s",
                run.run_no,
                summary["hits"],
                summary["answerable_total"],
                summary["refused"],
                summary["uncovered_total"],
            )
        except Exception as exc:  # noqa: BLE001 后台任务不能把异常抛回事件循环，否则任务静默消失
            logger.warning("评估 %s 失败：%s", run.run_no, exc)
            await self._mark_failed(run, f"{exc.__class__.__name__}: {exc}")

    async def _persist_item(
        self, run: KbEvalRun, row: dict[str, Any], *, done: int, next_case_no: str | None
    ) -> None:
        item = KbEvalRunItem(
            run_id=run.id,
            case_no=row["id"],
            kind=row["kind"],
            question=row["question"],
            expected_knowledge=row.get("expected_knowledge"),
            expect_keywords=list(row.get("expect_keywords") or []),
            expect_mode=row.get("expect_mode") or "any",
            expect_parts=[list(part) for part in (row.get("expect_parts") or [])] or None,
            review_note=row.get("review_note"),
            hit=bool(row["hit"]),
            recall_by_k=row["recall_by_k"],
            retrieved=row["retrieved"],
            answer=row["answer"],
            draft_leaks=list(row.get("draft_leaks") or []),
            elapsed_ms=int(row.get("elapsed_ms") or 0),
        )
        await self._uow.kb_eval_run_items.add(item)
        run.done = done
        run.current_case_no = next_case_no
        await self._uow.kb_eval_runs.add(run)
        await self._uow.commit()

    async def _finish_run(
        self,
        run: KbEvalRun,
        *,
        status: str,
        stats: dict[str, Any] | None = None,
        summary: dict[str, Any] | None = None,
        report: str | None = None,
        report_path: str | None = None,
        error: str | None = None,
    ) -> None:
        run.status = status
        run.current_case_no = None
        run.finished_at = datetime.now()
        if stats is not None:
            run.stats = stats
        if summary is not None:
            run.summary = summary
        if report is not None:
            run.report = report
        if report_path is not None:
            run.report_path = report_path
        if error is not None:
            run.error = error[:512]
        await self._uow.kb_eval_runs.add(run)
        await self._uow.commit()

    async def _mark_failed(self, run: KbEvalRun, error: str) -> None:
        """失败收尾。前面的异常可能已经把这条事务弄脏了，所以先回滚再重取一次行。"""
        run_no = run.run_no
        # 取号必须发生在回滚之前：回滚会把这一行标记成过期，之后读它的属性要隐式补一次 IO，
        # 而异步会话里那次 IO 会抛 MissingGreenlet——结果就是失败状态写不回表里，
        # 行永远停在 running，页面上一切看起来还在跑，而进程内的锁早就放了。
        try:
            await self._uow.rollback()
            fresh = await self._uow.kb_eval_runs.get_by_run_no(run_no)
            if fresh is None:
                return
            await self._finish_run(fresh, status="failed", error=error)
        except Exception:  # noqa: BLE001 失败收尾再失败只能记日志，否则原始错误就没人看得见了
            logger.exception("评估 %s 的失败状态写不回表里，需要人工核对这一行", run_no)

    # ------------------------------ 读 ------------------------------
    async def list_runs(self, limit: int = 10) -> list[KbEvalRunBriefOut]:
        rows = await self._uow.kb_eval_runs.list_recent(limit)
        return [_brief(run) for run in rows]

    async def run_detail(self, run_no: str) -> KbEvalRunOut:
        run = await self._require_run(run_no)
        items = await self._uow.kb_eval_run_items.list_by_run(run.id)
        names = await self._reviewer_names(items)
        return KbEvalRunOut(
            run_id=run.run_no,
            status=run.status,
            k=run.k,
            k_sweep=list(run.k_sweep),
            generate=run.generate,
            write_file=run.write_file,
            created_at=run.created_at,
            finished_at=run.finished_at,
            total=run.total,
            done=run.done,
            current=run.current_case_no,
            stats=run.stats or {},
            rows=[_row_out(item, names.get(item.reviewed_by), run.k) for item in items],
            summary=run.summary,
            report=run.report,
            report_path=run.report_path,
            error=run.error,
        )

    async def _reviewer_names(self, items: Sequence[KbEvalRunItem]) -> dict[int, str]:
        """把评价人 ID 换成姓名。一次 IN 查询，不按题逐次查。

        这一页调度员也要读，"评价人 1" 那种数字他得再去用户表里翻一遍才能知道是谁，
        而人工评价这一栏的意义就是查得到是谁判的。用户被删掉时取不到名字，
        前端与报表都退回显示 ID，不会把已经填过的评价显示成空。
        """
        ids = {item.reviewed_by for item in items if item.reviewed_by}
        if not ids:
            return {}
        users = await self._uow.users.list_all(filters={"id": list(ids)}, limit=len(ids))
        return {user.id: (user.real_name or user.username) for user in users}

    async def compare(self, left_no: str, right_no: str) -> KbEvalCompareOut:
        """两次运行按题号对齐。谁缺了题号就留空那一侧，不是丢弃那一行。"""
        left = await self._require_run(left_no)
        right = await self._require_run(right_no)
        items = await self._uow.kb_eval_run_items.list_by_run_ids([left.id, right.id])
        names = await self._reviewer_names(items)
        by_run: dict[int, dict[str, KbEvalRowOut]] = {left.id: {}, right.id: {}}
        # 两侧各自的 K：分项得分是"前 K 条覆盖几个分项"，比的是两次运行当时的取值，
        # 拿同一个 K 去算两边，就等于把右轮的分数按左轮的上下文长度重算了一遍
        k_by_run = {left.id: left.k, right.id: right.k}
        order: list[str] = []
        for item in items:
            bucket = by_run.get(item.run_id)
            if bucket is None:
                continue
            if item.case_no not in order:
                order.append(item.case_no)
            bucket[item.case_no] = _row_out(
                item, names.get(item.reviewed_by), k_by_run[item.run_id]
            )
        # 左边的顺序就是先跑那一轮的出题顺序；右边新增的题号追加在尾部
        order = [no for no in order if no in by_run[left.id]] + [
            no for no in order if no in by_run[right.id] and no not in by_run[left.id]
        ]
        return KbEvalCompareOut(
            left=_brief(left),
            right=_brief(right),
            rows=[
                KbEvalCompareRowOut(
                    case_no=no, left=by_run[left.id].get(no), right=by_run[right.id].get(no)
                )
                for no in order
            ],
        )

    async def _require_run(self, run_no: str) -> KbEvalRun:
        run = await self._uow.kb_eval_runs.get_by_run_no(run_no)
        if run is None:
            raise NotFoundError("评估记录", run_no)
        return run

    # ------------------------------ 人工评价 ------------------------------
    async def review_item(
        self, item_id: int, payload: KbEvalReviewIn, *, user_id: int | None = None
    ) -> KbEvalRowOut:
        """把一道题的人工结论写进逐题行，并用同一套函数重算那一次运行的指标与报表。

        重算而不是另拼一份：报表和页面必须继续说同一个数字，
        而这两个数字现在都由 ``metrics()`` 从同一批行里算。
        """
        item = await self._uow.kb_eval_run_items.get_or_raise(item_id, "评估逐题结果")
        if payload.review_ok is not None and item.answer is None:
            raise BusinessValidationError(
                "这一轮只测了召回，没有回答可以评；要看回答质量请取消勾选「只测召回」重跑一次"
            )
        if payload.review_ok is None:
            item.review_ok = None
            item.review_comment = None
            item.reviewed_by = None
            item.reviewed_at = None
        else:
            item.review_ok = payload.review_ok
            item.review_comment = payload.review_comment
            item.reviewed_by = user_id
            item.reviewed_at = datetime.now()
        item = await self._uow.kb_eval_run_items.add(item)
        await self._uow.commit()
        run = await self._recalculate_run(item.run_id)
        names = await self._reviewer_names([item])
        return _row_out(item, names.get(item.reviewed_by), run.k if run else None)

    async def _recalculate_run(self, run_id: int) -> KbEvalRun | None:
        """评价变了，指标与报表就重算。只改表里的版本，报表文件不动。

        把这一行返回给调用方，是为了让 ``review_item`` 顺手取到那一次运行的 K——
        分项得分是"前 K 条覆盖几个分项"，没有 K 就算不出这一格。

        文件不跟着改是有原因的：全平台只有一个 ``检索评估报告.md``，
        回填半年前那次运行的评价会把当前那份盖成旧的。文件是跑批收尾当时的快照，
        页面上下载到的才是带评价的最新版本，两处各说各的时候都说得清是哪一份。
        """
        run = await self._uow.kb_eval_runs.get(run_id)
        if run is None or run.status != "succeeded":
            # 没跑完的运行没有报表可重算，指标也还是空的
            return run
        items = await self._uow.kb_eval_run_items.list_by_run(run_id)
        names = await self._reviewer_names(items)
        rows = [_row_dict(item, names.get(item.reviewed_by), run.k) for item in items]
        run.summary = metrics(rows, k=run.k, sweep=run.k_sweep)
        run.report = render_report(
            run.stats or {},
            rows,
            k=run.k,
            sweep=run.k_sweep,
            generate=run.generate,
            ran_at=run.created_at,
        )
        await self._uow.kb_eval_runs.add(run)
        await self._uow.commit()
        return run

    # ------------------------------ 启动收尾 ------------------------------
    async def reconcile_interrupted(self) -> int:
        """把上一次进程留下的 running 行改成 failed。

        本进程不可能有先于启动的跑批，所以启动时看到的 running 全是僵尸。
        不收尾的话，历史列表会永远挂着一条"跑批中 3/10"，而它对应的进程早没了。
        """
        stale = await self._uow.kb_eval_runs.list_running()
        for run in stale:
            await self._finish_run(
                run,
                status="failed",
                error="服务重启，跑批中断；已完成的题目仍留在结果表里",
            )
        if stale:
            logger.warning("评估跑批启动收尾：%s 条 running 行已改为中断", len(stale))
        return len(stale)


def _nth_case_no(payloads: Sequence[dict[str, Any]], done: int) -> str | None:
    """第 done 题跑完之后，下一题是谁。跑到底就是 None。"""
    return payloads[done]["id"] if done < len(payloads) else None


def _brief(run: KbEvalRun) -> KbEvalRunBriefOut:
    return KbEvalRunBriefOut(
        run_id=run.run_no,
        status=run.status,
        k=run.k,
        generate=run.generate,
        write_file=run.write_file,
        created_at=run.created_at,
        finished_at=run.finished_at,
        total=run.total,
        done=run.done,
        summary=run.summary,
        error=run.error,
    )


def _row_dict(
    item: KbEvalRunItem, reviewer_name: str | None = None, k: int | None = None
) -> dict[str, Any]:
    """结果行 → evaluate() 那种题面字典，好让 metrics/render_report 复用同一套算法。

    名次几个量不另存列，一律从 ``retrieved`` 的证据格回读：存一份数字、再留一份能推出它的证据，
    迟早会不一致——尤其改了判定关键词之后重算的那一次，数字该跟着证据走。
    ``k`` 只有分项得分要用（前 K 条覆盖几个分项），取不到就不填这一格。
    """
    row: dict[str, Any] = {
        "id": item.case_no,
        "kind": item.kind,
        "question": item.question,
        "expected_knowledge": item.expected_knowledge,
        "expect_keywords": list(item.expect_keywords),
        "expect_mode": item.expect_mode,
        "expect_parts": [list(part) for part in (item.expect_parts or [])] or None,
        "review_note": item.review_note,
        "hit": item.hit,
        "recall_by_k": dict(item.recall_by_k),
        "retrieved": list(item.retrieved),
        "answer": item.answer,
        "draft_leaks": list(item.draft_leaks),
        "elapsed_ms": item.elapsed_ms,
        "review_ok": item.review_ok,
        "review_comment": item.review_comment,
        "reviewed_by": item.reviewed_by,
        "reviewed_by_name": reviewer_name,
        "reviewed_at": item.reviewed_at,
    }
    row["first_rank"] = first_rank(row)
    row["full_rank"] = full_rank(row)
    row["part_score"] = part_score_at(row, k) if k is not None else None
    return row


def _row_out(
    item: KbEvalRunItem, reviewer_name: str | None = None, k: int | None = None
) -> KbEvalRowOut:
    return KbEvalRowOut.model_validate({**_row_dict(item, reviewer_name, k), "item_id": item.id})
