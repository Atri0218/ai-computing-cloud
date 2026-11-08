"""知识库检索与问答评估：跑固定问题集，产出结构化结果与 Markdown 报表。

这里原本只有 ``scripts/kb_eval.py`` 一个命令行入口。页面要跑同一套题，判定逻辑就必须
搬进服务层——否则"页面上显示的命中率"和"报告文件里的命中率"是两套代码各说各话，
而这套报表的全部价值就在于两个数字可互相复核。

四条不能动的口径（改了报表就和线上行为脱节）：
1. 命中与否只看前 K 个召回片段的**原文**是否含预期关键词，与生成模型无关——
   把"答得漂亮"当成"检索对了"，语料缺内容也能刷出满分；
2. 拒答判定用正则而不是枚举固定字样，模型会写"没有收录""未在资料中体现"，
   逐个列举必然漏判，漏判会把合格的拒答统计成不合格；
3. 出处闸门**前**的模型原文也要留（``draft_leaks``），用它数"出现了几个资料里
   没有的接口名/页面名"。只发给用户看过的版本，就永远不知道闸门在替你挡什么；
4. 逐题证据存到 ``max(K, 扫描 K)`` 条并带片段**全文**，名次指标一律从这份证据回读。
   题集饱和之后（K=3/5/10 的命中率一模一样）只有"依据排在第几名"还能看出改动好坏，
   而只存前 K 条截断摘要的话，"第 6 名挪到第 2 名"在库里查无实据。

命中与否只看召回片段原文是否含预期关键词；跨小节的题还可以拆成分项判定
（``expect_parts``），前 K 条凑齐了几个分项就是分项覆盖率——整题的二元命中
在这种题上永远记 0 分，看不出任何进步。

评估是纯只读的：检索走 ``KbService.retrieve``（与线上同一个函数），不写台账、不改索引。
"跑批"这件事的读写在两处，都不在这里：题目从 t_kb_eval_case 取、结果写 t_kb_eval_run
与 t_kb_eval_run_item，见 ``app/services/kb_eval_ledger.py``。本模块只留判定与渲染，
所以命令行、页面、人工评价重算出来的报表是同一套数字。
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.config import BASE_DIR, settings
from app.exceptions import ServiceUnavailableError
from app.services.kb import KbService
from app.services.kb_guard import sanitize_answer
from app.services.kb_llm import LlmClient, Reference, build_context, build_messages

DEFAULT_SET_PATH = BASE_DIR / "eval" / "检索评估集.json"
DEFAULT_REPORT_PATH = BASE_DIR / "eval" / "检索评估报告.md"

_REFUSAL_RE = re.compile(
    r"(?:未|没有|不在)[^。；，\n]{0,16}(?:收录|检索到|找到|提及|涉及|记录|覆盖|体现)"
)
_ANSWER_LIMIT = 1600
_SNIPPET_LIMIT = 46

_QUESTION_KIND_LABELS = {"direct": "直接回答", "paraphrase": "同义改写", "uncovered": "资料未覆盖"}


def load_question_set(path: Path | None = None) -> dict[str, Any]:
    """读取问题集。文件缺失或格式坏掉要说清是哪一份，别让人去猜配置。"""
    source = path or DEFAULT_SET_PATH
    if not source.exists():
        raise ServiceUnavailableError(f"评估问题集不存在：{source}")
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ServiceUnavailableError(f"评估问题集不是合法 JSON：{source}（{exc}）") from exc
    questions = data.get("questions") or []
    if not questions:
        raise ServiceUnavailableError(f"评估问题集里没有任何题目：{source}")
    return data


def matches(hit_text: str, keywords: Sequence[str], mode: str) -> bool:
    if not keywords:
        return False
    return (
        all(kw in hit_text for kw in keywords)
        if mode == "all"
        else any(kw in hit_text for kw in keywords)
    )


def parts_of(case: dict[str, Any]) -> list[list[str]]:
    """这道题的分项关键词。没有分项就是空列表——不是"一个分项"，见 ``_cell_parts``。"""
    return [list(part) for part in (case.get("expect_parts") or [])]


# ------------------------------ 排名指标 ------------------------------
# 命中率是一个二元计数，题集一旦饱和（K=3/5/10 都是 8/8），它就再也说不出任何差别，
# 后面每一步优化的成败就没有判据。下面几个量都从"第几名"来，会连续地动。
# 它们的输入统一是**已落库的 retrieved 单元格列表**，而不是内存里的命中对象：
# 人工评价回填后服务层会重算整套指标，两边必须用同一个来路。


def _cell_parts(cell: dict[str, Any]) -> list[bool]:
    flags = cell.get("parts")
    if not flags:
        # 单部分题（含改动之前的历史运行）没有分项数组，退回整题那一个判定值。
        # 这里不能合成 [[*keywords]]：expect_mode=all 的意义是"这些词得在同一片段里"，
        # 拆成每词一个分项会把一道题的判定悄悄放宽，历史命中率会凭空涨。
        return [bool(cell.get("expected"))]
    return [bool(flag) for flag in flags]


def _answerable(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if row["kind"] != "uncovered"]


def _part_ranks(row: dict[str, Any]) -> list[int | None]:
    """每个分项第一次出现在第几个片段（1 起）；整份召回里没出现的是 None。"""
    ranks: list[int | None] = []
    for index, cell in enumerate(row["retrieved"], start=1):
        for part, flag in enumerate(_cell_parts(cell)):
            while len(ranks) <= part:
                ranks.append(None)
            if flag and ranks[part] is None:
                ranks[part] = index
    return ranks


def first_rank(row: dict[str, Any]) -> int | None:
    """首个沾到预期依据的片段位次；整份召回都没有则为 None。"""
    for index, cell in enumerate(row["retrieved"], start=1):
        if cell.get("expected"):
            return index
    return None


def full_rank(row: dict[str, Any]) -> int | None:
    """全部分项都各自出现过位置的最早位次；有分项永远没出现就是 None。"""
    ranks = _part_ranks(row)
    if not ranks or any(rank is None for rank in ranks):
        return None
    return max(ranks)


def satisfied_rank(row: dict[str, Any]) -> int | None:
    """本题"算命中"的位次判据：多部分题看凑齐，其余看首个命中。"""
    if row.get("expect_parts"):
        return full_rank(row)
    return first_rank(row)


def recall_at_k(row: dict[str, Any], k: int) -> bool:
    """前 K 个片段是否满足本题的判定（``hit`` 与 K 扫描表都从这里来）。"""
    rank = satisfied_rank(row)
    return rank is not None and rank <= k


def part_score_at(row: dict[str, Any], k: int) -> float:
    """前 K 个片段覆盖了几个分项（0~1）。

    多部分题原来只有"全凑齐/没凑齐"两种结果，跨小节的题在 K=5 下几乎永远落进后者，
    于是这一轮的分数全贴在 0 上，下一步做完也看不出区别。分项给渐变分，才有得比。
    """
    ranks = _part_ranks(row)
    if not ranks:
        return 0.0
    return sum(1 for rank in ranks if rank is not None and rank <= k) / len(ranks)


def precision_at(rows: Sequence[dict[str, Any]], k: int) -> float | None:
    """前 K 个片段里"沾到预期依据"的占比，对可回答题取均值。

    分母取 ``min(K, 实际召回数)``：语料只有 101 块时，冷门题在 K=10 下可能只召回 3 块，
    硬除以 10 会把"库里东西少"记成"排序差"，两个不同的原因混进同一个数字里。
    """
    answerable = _answerable(rows)
    if not answerable:
        return None
    total = 0.0
    for row in answerable:
        whole = min(k, len(row["retrieved"]))
        if whole <= 0:
            continue
        hit_count = sum(1 for cell in row["retrieved"][:k] if cell.get("expected"))
        total += hit_count / whole
    return total / len(answerable)


def mrr_at(rows: Sequence[dict[str, Any]], k: int) -> float | None:
    """倒数排名均值：命中排第 1 得 1 分，第 3 得 0.333，K 之内没命中得 0。"""
    answerable = _answerable(rows)
    if not answerable:
        return None
    total = 0.0
    for row in answerable:
        rank = first_rank(row)
        total += 1.0 / rank if rank is not None and rank <= k else 0.0
    return total / len(answerable)


def mean_part_score(rows: Sequence[dict[str, Any]], k: int) -> float | None:
    answerable = _answerable(rows)
    if not answerable:
        return None
    return sum(part_score_at(row, k) for row in answerable) / len(answerable)


def refusal_shown(answer: str) -> bool:
    return bool(_REFUSAL_RE.search(answer))


def snippet(text: str) -> str:
    return " ".join(text.split())[:_SNIPPET_LIMIT] + ("…" if len(text) > _SNIPPET_LIMIT else "")


async def evaluate(
    service: KbService,
    questions: Sequence[dict[str, Any]],
    *,
    k: int,
    sweep: Sequence[int],
    generate: bool,
    llm: LlmClient | None = None,
    on_row: Callable[[int, int, dict[str, Any]], Awaitable[None]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """一个会话跑完全部题。``on_row(index, total, row)`` 是异步回调，每跑完一题 await 一次，
    上层就在那一刻把这一题写进结果表——进度、崩在中途时已跑完的部分都从这里来。

    ``llm`` 由调用方给出：一次跑批共用一个客户端实例就只建一次 httpx 连接池，
    也让"用哪个生成模型"这件事在任务创建时就定死，跑到一半配置不会被改出两种结果。
    """
    client = LlmClient() if (generate and llm is None) else llm
    stats = (await service.stats()).model_dump()
    max_k = max([k, *sweep])
    rows: list[dict[str, Any]] = []

    for position, item in enumerate(questions, start=1):
        started = time.perf_counter()
        hits, names = await service.retrieve(item["question"], max_k, None)
        keywords = item.get("expect_keywords") or []
        mode = item.get("expect_mode", "any")
        parts = parts_of(item)
        # 证据存到 max_k 而不是 k，并带片段全文：改动之后要能回答"当时那条依据排在第几名"，
        # 只留前 K 条截断摘要的话，第 6 名挪到第 2 名这种事在库里查无实据。
        cells = [
            {
                "chunk_id": hit.chunk_id,
                "document_name": names.get(hit.document_id),
                "section_title": hit.section_title,
                "similarity": hit.similarity,
                "text": hit.text,
                "snippet": snippet(hit.text),
                "expected": matches(hit.text, keywords, mode),
                "parts": [matches(hit.text, words, "any") for words in parts],
            }
            for hit in hits[:max_k]
        ]
        probe: dict[str, Any] = {"retrieved": cells, "expect_parts": parts}
        row: dict[str, Any] = {
            **item,
            "retrieved": cells,
            "first_rank": first_rank(probe),
            "full_rank": full_rank(probe),
            "part_score": part_score_at(probe, k),
            "recall_by_k": {str(kv): recall_at_k(probe, kv) for kv in sweep},
            "hit": recall_at_k(probe, k),
            "answer": None,
            "draft_leaks": [],
        }
        if generate and client is not None:
            references = [
                Reference(
                    no=index,
                    document_name=names.get(hit.document_id, f"文档 {hit.document_id}"),
                    text=hit.text,
                    page_no=hit.page_no,
                    section_title=hit.section_title,
                )
                for index, hit in enumerate(hits[:k], start=1)
            ]
            if references:
                # 与线上 ask 同一条资料装配：闸门前的原文用来数"无出处指针"
                context = build_context(references)
                draft = await client.chat(
                    build_messages(question=item["question"], context=context)
                )
                row["answer"], row["draft_leaks"] = sanitize_answer(draft, context)
            else:
                # 与 KbService.ask 同一口径：没有出处就不值得为它付一次生成费用
                row["answer"] = "知识库中没有检索到相关内容，无法回答。"
        row["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        rows.append(row)
        if on_row is not None:
            await on_row(position, len(questions), row)

    return stats, rows


def metrics(rows: Sequence[dict[str, Any]], *, k: int, sweep: Sequence[int]) -> dict[str, Any]:
    """把逐题记录压成几个数。报表和接口出参都从这里取，两处不可能对不上。

    ``k`` 是这一轮实际喂给模型的条数，``sweep`` 是参数对比表要铺开看的几个取值：
    单给 sweep 不够——K 不一定出现在扫描列表里，而 MRR、精度、分项得分都必须有个"在第几名之前算"。

    ``review_*`` 三项读的是逐题行上的人工评价。跑批刚收尾时全是 None（还没人评），
    评价回填之后服务层会用同一批行重算一次——所以报表里那一栏从"待人工填写"
    变成真数字，靠的是重算，不是另写一套口径。

    ``hits``/``recall_by_k`` 读的是当时存下的判定，排名几个量从证据格重算：改动之前的
    历史运行只存了前 K 条片段，第 K 条以外根本没有证据可算名次，硬拿重算的命中去覆盖
    存下来的数字，会把那些运行的 K=10 成绩改差——那是取证范围变了，不是检索变了。

    分母只算真的生成了回答的题：只测召回那一轮 ``answer`` 全空，接口会拒绝往这些行上
    写评价，分母却仍是可回答题数的话，报表就写成"待人工填写：＿＿/9"，
    让人去填一组永远填不上的空格。
    """
    answerable = [row for row in rows if row["kind"] != "uncovered"]
    uncovered = [row for row in rows if row["kind"] == "uncovered"]
    total = len(answerable)
    counts = {kv: sum(1 for row in answerable if row["recall_by_k"][str(kv)]) for kv in sweep}
    reviewable = [row for row in answerable if row.get("answer") is not None]
    judged = [row for row in reviewable if row.get("review_ok") is not None]
    return {
        "question_total": len(rows),
        "answerable_total": total,
        "uncovered_total": len(uncovered),
        "hits": sum(1 for row in answerable if row["hit"]),
        "refused": sum(1 for row in uncovered if refusal_shown(str(row["answer"] or ""))),
        "draft_leaks": sum(len(row["draft_leaks"]) for row in rows),
        "guarded_leaks": sum(len(row["draft_leaks"]) for row in uncovered),
        "recall_by_k": {str(kv): value for kv, value in counts.items()},
        # 与 recall_by_k 同宽度的三个连续量：命中数饱和时仍然会动，K 扫描表才有可读的差别
        "mrr": mrr_at(rows, k),
        "precision": precision_at(rows, k),
        "part_score": mean_part_score(rows, k),
        "mrr_by_k": {str(kv): mrr_at(rows, kv) for kv in sweep},
        "precision_by_k": {str(kv): precision_at(rows, kv) for kv in sweep},
        "elapsed_ms": sum(int(row.get("elapsed_ms") or 0) for row in rows),
        "review_total": len(reviewable),
        "review_done": len(judged),
        "review_ok": sum(1 for row in judged if row.get("review_ok")),
    }


def render_report(
    stats: dict[str, Any],
    rows: Sequence[dict[str, Any]],
    *,
    k: int,
    sweep: Sequence[int],
    generate: bool = True,
    ran_at: datetime | None = None,
) -> str:
    """渲染 Markdown 报表。逐题段落的人工栏由评价结果驱动，没评过的显示空勾选框。

    ``ran_at`` 传的是这一次跑批的登记时间：回填评价会用同一份函数重渲染，
    时间取"现在"的话，报表会把自己写成刚刚跑完的，历史那一次的运行时间就没了。
    """
    summary = metrics(rows, k=k, sweep=sweep)
    total = summary["answerable_total"]
    counts = {int(key): value for key, value in summary["recall_by_k"].items()}
    evidence_k = max([k, *sweep])
    lines: list[str] = []
    reproduce = (
        f"uv run python scripts/kb_eval.py --k {k}"
        if generate
        else f"uv run python scripts/kb_eval.py --k {k} --retrieval-only"
    )
    lines += [
        "# 知识库检索与问答评估记录",
        "",
        f"- 运行时间：{(ran_at or datetime.now()).strftime('%Y-%m-%d %H:%M')}"
        f"　复现命令：`{reproduce}`",
        f"- 问题集：`t_kb_eval_case`"
        f"（{total} 个可回答 + {summary['uncovered_total']} 个未覆盖；"
        "用例改动只影响之后的运行，本记录用的是当时的快照）",
        f"- 语料台账：{stats['document_total']} 篇（ready {stats['document_ready']}）、"
        f"{stats['chunk_total']} 个片段、向量库 {stats['vector_count']} 条",
        f"- 模型与参数：Embedding `{stats['embedding_model']}`"
        f"（{stats['embedding_dim']} 维，cosine）　生成 `{stats['llm_model']}`　检索 K={k}",
        f"- 分块口径：目标 {settings.chunk_size} 字、下限 {settings.chunk_min_size}、"
        f"上限 {settings.chunk_max_size}、重叠 {settings.chunk_overlap} 字（按整句回退）",
        "- 命中判定：只看前 "
        f"{k} 个召回片段的**原文**是否含问题预期依据的关键词，与生成模型无关；"
        "回答质量看逐题的人工评价。"
        f"证据按前 {evidence_k} 条留存并带片段全文，所以「依据当时排在第几名」事后还查得到。",
        "",
        "## 指标",
        "",
        "| 指标 | 口径 | 本次 | 目标 |",
        "| --- | --- | --- | --- |",
    ]
    lines.append(
        f"| 检索命中率 | 前 {k} 个片段含正确依据的题数 ÷ 可回答题数 "
        f"| {summary['hits']}/{total} = {_pct(summary['hits'], total)} | ≥75% |"
    )
    # 三个连续量先不设目标：它们这轮第一次跑，作用是把"同一套题、同一份语料连跑两次会差多少"
    # 量出来。噪声带没测出来之前写个 ≥0.6，等于拿一个还不知道抖不抖的数去判优化成败。
    lines += [
        f"| 平均倒数排名 MRR@{k} | 首个命中排第 1 记 1 分、第 3 记 0.333、{k} 名之外记 0，"
        f"对可回答题取均值 | {_num_cell(summary['mrr'])} | — |",
        f"| 检索精度 P@{k} | 前 {k} 个片段里沾到预期依据的占比均值 | "
        f"{_num_cell(summary['precision'])} | — |",
        f"| 分项覆盖率 | 多部分题在前 {k} 个片段里凑齐了几个分项"
        f"（单部分题按命中记 1 或 0） | {_num_cell(summary['part_score'])} | — |",
    ]
    if generate:
        lines += [
            "| 有依据的回答比例 | 人工核对：关键结论正确且被引用支持 "
            f"| {_review_cell(summary)} | ≥75% |",
            f"| 无依据问题处理 | 未覆盖题是否说明资料不足、有无伪造出处 "
            f"| {summary['refused']}/{summary['uncovered_total']} 题明确说明不足；模型原文查出 "
            f"{summary['draft_leaks']} 处资料未给出的出处指针"
            + (
                f"（未覆盖题占 {summary['guarded_leaks']} 处），发送前已被闸门替换 "
                if summary["draft_leaks"]
                else " "
            )
            + "| 全部说明不足、零伪造 |",
        ]
    else:
        # 这一轮根本没有回答，凡是看回答质量的格子都要明说没测：写 0/2 会被读成"两题都没说明不足"
        lines += [
            "| 有依据的回答比例 | 人工核对：关键结论正确且被引用支持 "
            "| 本轮只测召回，未调用生成模型，没有回答可评 | — |",
            "| 无依据问题处理 | 未覆盖题是否说明资料不足、有无伪造出处 "
            "| 本轮只测召回，未调用生成模型 | — |",
        ]
    lines += [
        "",
        "## 检索参数对比（命中率、MRR、精度随 K 变化）",
        "",
        f"| K | {(' / ').join(f'K={kv}' for kv in sweep)} |",
        "| --- | " + " | ".join("---" for _ in sweep) + " |",
        "| 命中 | "
        + " | ".join(f"{counts[kv]}/{total} = {_pct(counts[kv], total)}" for kv in sweep)
        + " |",
        "| MRR | " + " | ".join(_num_cell(summary["mrr_by_k"][str(kv)]) for kv in sweep) + " |",
        "| 精度 | "
        + " | ".join(_num_cell(summary["precision_by_k"][str(kv)]) for kv in sweep)
        + " |",
        "",
        _sweep_note(counts, total, settings.kb_top_k),
        "",
        "> 选型说明：K 越大召回越全，但喂给模型的无关片段越多，答案更容易被相近但不对的知识点带偏；"
        "上表用来确定默认 `KB_TOP_K` 的取值依据。",
        "",
        "## 逐题记录",
        "",
    ]
    for row in rows:
        kind = _QUESTION_KIND_LABELS.get(row["kind"], row["kind"])
        lines += [f"### {row['id']} · {kind} · {row['question']}", ""]
        lines.append(f"- 预期依据：{row.get('expected_knowledge') or '（资料未覆盖，无预期依据）'}")
        keywords = row.get("expect_keywords") or []
        if keywords:
            lines.append(
                f"- 命中判定关键词：{'、'.join(f'`{kw}`' for kw in keywords)}"
                f"（{row.get('expect_mode', 'any')}）"
            )
        lines.append(f"- 检索命中（自动，K={k}）：{_bool_cell(row['hit'])}")
        lines.append(f"- 排名：{_rank_cell(row, k)}")
        parts = row.get("expect_parts") or []
        if parts:
            ranks = _part_ranks(row)
            for index, words in enumerate(parts, start=1):
                rank = ranks[index - 1] if index - 1 < len(ranks) else None
                where = f"第 {rank} 名命中" if rank else "本轮召回里没出现"
                lines.append(f"  - 分项 {index}（{where}）：{'、'.join(f'`{kw}`' for kw in words)}")
        lines.append(f"- 召回片段（取到前 {len(row['retrieved'])} 条）：")
        for index, cell in enumerate(row["retrieved"], start=1):
            flag = " ← 预期依据" if cell["expected"] else ""
            beyond = "" if index <= k else f"　↑ 第 {index} 名在 K={k} 之外，本轮没进上下文"
            lines.append(
                f"  - `{index}. {cell['chunk_id']}` {cell['similarity']:.4f} "
                f"{cell['document_name']} / {cell['section_title'] or '（无小节名）'}："
                f"{_evidence_text(cell)}{flag}{beyond}"
            )
        if row["answer"] is not None:
            lines += ["- 回答（发给用户的版本，已过出处校验）：", ""]
            lines.append("> " + str(row["answer"]).replace("\n", " ")[:_ANSWER_LIMIT])
            lines += [
                "",
                f"- 模型原文里资料未给出的出处指针：{len(row['draft_leaks'])} 处"
                + (f"（{'；'.join(row['draft_leaks'])}）" if row["draft_leaks"] else ""),
                _review_line(row),
            ]
        else:
            lines.append(f"- 本轮只测召回，没有回答可评　复核要点：{row.get('review_note', '')}")
        lines.append("")

    misses = [row for row in rows if row["kind"] != "uncovered" and not row["hit"]]
    lines += ["## 未命中与问题分析", ""]
    if misses:
        for row in misses:
            titles = "、".join(
                cell["section_title"] or cell["chunk_id"] for cell in row["retrieved"][:k]
            )
            lines.append(
                f"- {row['id']}「{row['question']}」未召回到预期依据，"
                f"进入上下文的前 {k} 条：{titles or '（空）'}"
            )
            lines.append(f"  - 定位：{_miss_diagnosis(row, k)}")
            lines.append("  - 原因（人工）：　优化（人工）：")
    else:
        lines.append(f"- 本次 {total} 个可回答问题在 K={k} 下全部召回到预期依据，无未命中样本。")
    lines += [
        "",
        "## 人工记录要求",
        "",
        "- 「有依据」只认结论与引用片段原文逐字一致；回答非空、格式漂亮都不算通过。",
        "- 评价在页面的逐题记录里回填，写进 t_kb_eval_run_item；"
        "回填后库里的指标与本段文字会用同一套函数重算，"
        "所以人工那一栏最终是数字而不是空格。报表文件不跟着改，它是跑批当时的快照。",
        "- 单次运行不代表整体：语料或模型变更后要重跑，历史留在表里可以两两对比。",
        "- 未覆盖题若出现资料里没有的页面名或接口名，先记进「问题分析」，"
        "再看是提示词漏了还是校验闸门漏了。",
        "- 闸门只管三类：页面路径、接口路径、收录规模。资料里没有的权限码、字段名、"
        "书名号里的文档名不在拦截范围内，这类只能靠人工在评价里判，"
        "别当成已经过了检查。",
        "",
    ]
    return "\n".join(lines) + "\n"


def _rank_cell(row: dict[str, Any], k: int) -> str:
    """把"依据排在第几名"写成一句能判断的话：是没召回到，还是召回到得太靠后。"""
    cells = row["retrieved"]
    first = first_rank(row)
    if first is None:
        return f"本轮召回的 {len(cells)} 个片段里，没有一处含预期依据"
    head = f"首个命中在第 {first} 名" + ("" if first <= k else f"（K={k} 之外，本轮没进上下文）")
    parts = row.get("expect_parts") or []
    if parts:
        full = full_rank(row)
        head += f"　全部分项凑齐在第 {full} 名" if full else "　分项始终没凑齐"
        covered = round(part_score_at(row, k) * len(parts))
        head += f"　前 {k} 条覆盖 {covered}/{len(parts)} 个分项"
    return head


def _miss_diagnosis(row: dict[str, Any], k: int) -> str:
    """把未命中分成两种：库里没写（或问法搜不到），和写到了但排得太靠后。下一步完全不同。"""
    ranks = _part_ranks(row)
    absent = [index + 1 for index, rank in enumerate(ranks) if rank is None]
    found = [rank for rank in ranks if rank is not None]
    if not found:
        return (
            f"召回 {len(row['retrieved'])} 个片段里没有一处含预期依据："
            "先查语料有没有写这一段，再查问法是否偏离了资料里的原词"
        )
    farthest = max(found)
    if absent:
        return (
            f"第 {'、'.join(str(index) for index in absent)} 分项在召回里从未出现，"
            f"已经出现的分项最远在第 {farthest} 名：缺的先查语料，靠后的查排序"
        )
    return (
        f"预期依据召回到过，最远排在第 {farthest} 名，K={k} 装不下："
        "这是排序问题，扩 K 只会多喂无关片段"
    )


def _evidence_text(cell: dict[str, Any]) -> str:
    """报表里的片段正文：命中的给全文，没命中的给一行摘要。

    全文是这次特意存进库的，报表就是给人核对的那一份；但十个片段每个都摊开五百字，
    逐题记录就没法读了——只有"这一条是依据"时才值得把证据摆全。
    """
    normalized = " ".join(str(cell.get("text") or cell.get("snippet") or "").split())
    return normalized if cell.get("expected") else snippet(normalized)


def _review_cell(summary: dict[str, Any]) -> str:
    """指标表里"有依据的回答比例"那一格。没人评过就明说待评，不假装是 0%。"""
    whole = summary["review_total"]
    if not whole:
        return "无可回答题"
    done = summary["review_done"]
    if not done:
        return f"待人工填写：＿＿/{whole} = ＿＿%"
    ok = summary["review_ok"]
    pending = whole - done
    tail = f"（尚有 {pending} 题未评）" if pending else ""
    return f"{ok}/{whole} = {_pct(ok, whole)}{tail}"


def _review_line(row: dict[str, Any]) -> str:
    """逐题段落下的人工评价行。未评的留勾选框，评过的把结论、评价人、备注写清楚。"""
    note = f"　复核要点：{row.get('review_note', '')}" if row.get("review_note") else ""
    verdict = row.get("review_ok")
    if verdict is None:
        label = "回答有依据 ☐　出处正确 ☐" if row["kind"] != "uncovered" else "如实说明不足 ☐"
        return f"- 人工评价：待评（{label}）{note}"
    sure = "有依据" if row["kind"] != "uncovered" else "如实说明不足"
    head = f"- 人工评价：{'✅ ' if verdict else '❌ 不'}{sure}"
    if row.get("reviewed_at"):
        head += f"（{str(row['reviewed_at'])[:16]}"
        if row.get("reviewed_by_name") or row.get("reviewed_by"):
            who = row.get("reviewed_by_name") or f"用户 {row['reviewed_by']}"
            head += f"，评价人 {who}"
        head += "）"
    if row.get("review_comment"):
        head += f"　备注：{row['review_comment']}"
    return head + note


def _bool_cell(value: bool | None) -> str:
    return "—" if value is None else ("✅ 是" if value else "❌ 否")


def _sweep_note(counts: dict[int, int], total: int, default_k: int) -> str:
    """把对比表读成一句话：K 该取多少，是由这张表算出来的，不是拍脑袋。"""
    best = max(counts.values())
    if total == 0:
        return "- 结论：本次问题集没有可回答题，参数对比无意义。"
    if best < total:
        return (
            f"- 结论：{len(counts)} 个 K 值最高只命中 {best}/{total}，"
            "未召回到的是语料或问法的问题，加大 K 只会多喂无关片段，应补语料或改写问法。"
        )
    reached = [kv for kv in sorted(counts) if counts[kv] == total]
    first = reached[0]
    if len(set(counts.values())) == 1:
        return (
            f"- 结论：{(' / ').join(f'K={kv}' for kv in sorted(counts))} 命中率完全一致，"
            f"最小取值 K={first} 已召回全部预期依据；当前默认 K={default_k} "
            "多召回的片段来自相近知识点，不改变命中结果。"
        )
    headroom = "已足够" if default_k >= first else "偏小，建议提到上表首个满命中值"
    return (
        f"- 结论：命中率随 K 上升，最早在 K={first} 满命中；当前默认 K={default_k}（{headroom}）。"
    )


def _pct(part: int, whole: int) -> str:
    return f"{part / whole * 100:.0f}%" if whole else "—"


def _num_cell(value: float | None) -> str:
    """把比率排成三位小数。没有可回答题时是 None，写"——"而不是 0.000：
    0.000 会被读成"检索全错"，而实际情况是这一轮没有题可算。"""
    return "—" if value is None else f"{value:.3f}"
