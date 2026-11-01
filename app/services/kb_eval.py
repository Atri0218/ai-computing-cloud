"""知识库检索与问答评估：跑固定问题集，产出结构化结果与 Markdown 报表。

这里原本只有 ``scripts/kb_eval.py`` 一个命令行入口。页面要跑同一套题，判定逻辑就必须
搬进服务层——否则"页面上显示的命中率"和"报告文件里的命中率"是两套代码各说各话，
而这套报表的全部价值就在于两个数字可互相复核。

三条不能动的口径（改了报表就和线上行为脱节）：
1. 命中与否只看前 K 个召回片段的**原文**是否含预期关键词，与生成模型无关——
   把"答得漂亮"当成"检索对了"，语料缺内容也能刷出满分；
2. 拒答判定用正则而不是枚举固定字样，模型会写"没有收录""未在资料中体现"，
   逐个列举必然漏判，漏判会把合格的拒答统计成不合格；
3. 出处闸门**前**的模型原文也要留（``draft_leaks``），用它数"出现了几个资料里
   没有的接口名/页面名"。只发给用户看过的版本，就永远不知道闸门在替你挡什么。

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


def recall_at(hits: Sequence[Any], k: int, keywords: Sequence[str], mode: str) -> bool:
    """前 K 个片段里是否出现了预期依据（只看原文，不看生成结果）。"""
    return any(matches(hit.text, keywords, mode) for hit in hits[:k])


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
        row: dict[str, Any] = {
            **item,
            "retrieved": [
                {
                    "chunk_id": hit.chunk_id,
                    "document_name": names.get(hit.document_id),
                    "section_title": hit.section_title,
                    "similarity": hit.similarity,
                    "snippet": snippet(hit.text),
                    "expected": matches(hit.text, keywords, mode),
                }
                for hit in hits[:k]
            ],
            "recall_by_k": {str(kv): recall_at(hits, kv, keywords, mode) for kv in sweep},
            "hit": recall_at(hits, k, keywords, mode),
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


def metrics(rows: Sequence[dict[str, Any]], sweep: Sequence[int]) -> dict[str, Any]:
    """把逐题记录压成几个数。报表和接口出参都从这里取，两处不可能对不上。

    ``review_*`` 三项读的是逐题行上的人工评价。跑批刚收尾时全是 None（还没人评），
    评价回填之后服务层会用同一批行重算一次——所以报表里那一栏从"待人工填写"
    变成真数字，靠的是重算，不是另写一套口径。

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
    summary = metrics(rows, sweep)
    total = summary["answerable_total"]
    counts = {int(key): value for key, value in summary["recall_by_k"].items()}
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
        "回答质量看逐题的人工评价。",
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
        "## 检索参数对比（命中率随 K 变化）",
        "",
        f"| K | {(' / ').join(f'K={kv}' for kv in sweep)} |",
        "| --- | " + " | ".join("---" for _ in sweep) + " |",
        "| 命中 | "
        + " | ".join(f"{counts[kv]}/{total} = {_pct(counts[kv], total)}" for kv in sweep)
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
        lines.append("- 召回片段：")
        for cell in row["retrieved"]:
            flag = " ← 预期依据" if cell["expected"] else ""
            lines.append(
                f"  - `{cell['chunk_id']}` {cell['similarity']:.4f} "
                f"{cell['document_name']} / {cell['section_title'] or '（无小节名）'}："
                f"{snippet(cell['snippet'])}{flag}"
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
                cell["section_title"] or cell["chunk_id"] for cell in row["retrieved"]
            )
            lines += [
                f"- {row['id']}「{row['question']}」未召回到预期依据，当轮实际召回：{titles}",
                "  - 原因（人工）：　优化（人工）：",
            ]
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
