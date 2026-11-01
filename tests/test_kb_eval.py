"""评估链路的单测：判定口径、报表渲染、入参归一化与进程内那把锁。

沿用 test_kb/test_chat 的做法——不碰 MySQL、不调 Ollama、不花生成 token。
落库以后真要有数据才能验的部分（用例增删改、评价回填后指标重算、两次运行对比）
在 ``tests/test_kb_eval_ledger.py``，那个文件连真库；这里守的是
"判定函数与渲染函数在任何机器上都不会算错"。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from app.exceptions import ConflictError, ServiceUnavailableError
from app.models.kb_eval_case import KbEvalCase
from app.models.kb_eval_run_item import KbEvalRunItem
from app.schemas.kb import KbEvalCaseIn, KbEvalRunOut, KbEvalStartIn
from app.services.kb_eval import (
    DEFAULT_SET_PATH,
    evaluate,
    load_question_set,
    matches,
    metrics,
    recall_at,
    refusal_shown,
    render_report,
)
from app.services.kb_eval_ledger import _row_dict, case_payload  # noqa: SLF001 有意测内部映射
from app.tasks import kb_eval_runner
from pydantic import ValidationError


# ------------------------------------------------------------------ 判定口径
def test_matches_respects_all_and_any_modes() -> None:
    text = "后端采用 FastAPI + SQLAlchemy + MySQL"
    assert matches(text, ["FastAPI", "MySQL"], "all")
    assert not matches(text, ["FastAPI", "Vue3"], "all")
    assert matches(text, ["Vue3", "MySQL"], "any")
    assert not matches(text, [], "any"), "没给关键词就不能算命中，否则空列表恒真"


def test_recall_at_only_looks_at_the_first_k_hits() -> None:
    class _Hit:
        def __init__(self, text: str) -> None:
            self.text = text

    hits = [_Hit("无关"), _Hit("含东数西算"), _Hit("无关")]
    assert recall_at(hits, 2, ["东数西算"], "any")
    assert not recall_at(hits, 1, ["东数西算"], "any"), "依据排在 K 之外就不该记命中"


def test_refusal_regex_catches_wordings_that_a_fixed_list_would_miss() -> None:
    """拒答判定必须是正则：模型的说法不固定，逐个列举必然漏判。"""
    for answer in (
        "资料中没有收录相关内容",
        "当前知识库未检索到相关依据",
        "这部分不在已覆盖范围内",
        "文档里没有提及该流程",
    ):
        assert refusal_shown(answer), answer
    assert not refusal_shown("提交任务会自动从钱包扣款")


# ------------------------------------------------------------------ 入参归一化
def test_eval_start_normalizes_sweep_and_rejects_out_of_range() -> None:
    payload = KbEvalStartIn(k=5, k_sweep=[10, 3, 3, 5, 0, 999])
    assert payload.k_sweep == [3, 5, 10], "去重排序、夹进合法区间，报表才能横着比"

    with pytest.raises(ValidationError):
        KbEvalStartIn(k=5, k_sweep=[0, 999])  # 全被滤掉 → 空对比列，没有意义

    with pytest.raises(ValidationError):
        KbEvalStartIn(k=0)


def test_eval_start_defaults_to_not_touching_the_report_file() -> None:
    """默认不覆盖写 eval/检索评估报告.md：页面点一下就把留档报表冲掉太危险。"""
    assert KbEvalStartIn(k=5).write_file is False


# ------------------------------------------------------------------ 指标计算
def _row(
    qid: str,
    *,
    kind: str,
    hit: bool,
    answer: str | None,
    leaks: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": qid,
        "kind": kind,
        "question": f"{qid} 的问题",
        "hit": hit,
        "recall_by_k": {"3": hit, "5": hit},
        "retrieved": [],
        "answer": answer,
        "draft_leaks": leaks or [],
        "elapsed_ms": 120,
    }


def _rows() -> list[dict[str, Any]]:
    return [
        _row("Q1", kind="direct", hit=True, answer="东数西算工程。", leaks=["/api/v1/kb/ask"]),
        _row("Q2", kind="paraphrase", hit=False, answer="答非所问。"),
        _row("Q3", kind="uncovered", hit=False, answer="资料中没有收录该内容", leaks=["第 9 页"]),
        _row("Q4", kind="uncovered", hit=False, answer="可以的，没问题"),
    ]


def test_metrics_counts_hit_rate_only_over_answerable_questions() -> None:
    """未覆盖题不进命中率分母，否则"资料里本来就没有"会被算成检索失败。"""
    summary = metrics(_rows(), [3, 5])
    assert summary["answerable_total"] == 2
    assert summary["hits"] == 1
    assert summary["uncovered_total"] == 2
    assert summary["refused"] == 1, "只有一题真的说明了不足"
    assert summary["draft_leaks"] == 2
    assert summary["guarded_leaks"] == 1
    assert summary["recall_by_k"] == {"3": 1, "5": 1}
    assert summary["review_total"] == 2 and summary["review_done"] == 0, "没评过时不能谎称已评"


def test_review_counts_follow_the_verdict() -> None:
    """人工评价的分子分母都只算可回答题：未覆盖题的"如实说明不足"不进这个比例。"""
    rows = _rows()
    rows[0]["review_ok"] = True
    rows[1]["review_ok"] = False
    summary = metrics(rows, [3, 5])
    assert (summary["review_done"], summary["review_ok"]) == (2, 1)


def test_review_denominator_excludes_rows_without_an_answer() -> None:
    """只测召回那一轮 answer 全空，人工评价的分母得是 0。

    留着可回答题数当分母，报表就写成"待人工填写：＿＿/9"，而接口对这种行一律退回
    "这一轮只测了召回，没有回答可以评"——等于让人去填一组永远填不上的空格。
    """
    rows = [{**row, "answer": None} for row in _rows()]
    summary = metrics(rows, [3, 5])
    assert summary["answerable_total"] == 2, "命中率分母照旧算可回答题"
    assert (summary["review_total"], summary["review_done"]) == (0, 0)

    report = render_report(_STATS, rows, k=5, sweep=[3, 5], generate=False)
    assert "本轮只测召回，未调用生成模型，没有回答可评" in report
    assert "待人工填写" not in report
    assert "0/2 题明确说明不足" not in report, "没测过的指标不能报成零分"


_STATS = {
    "document_total": 1,
    "document_ready": 1,
    "chunk_total": 33,
    "vector_count": 33,
    "embedding_model": "bge-m3",
    "embedding_dim": 1024,
    "llm_model": "qwen-plus",
}


def test_render_report_and_metrics_read_the_same_numbers() -> None:
    """报表与接口出参共用一个 metrics，两处不可能对不上。"""
    report = render_report(_STATS, _rows(), k=5, sweep=[3, 5], generate=True)
    assert "1/2 = 50%" in report
    assert "1/2 题明确说明不足" in report
    assert "Q1 · 直接回答" in report and "Q4 · 资料未覆盖" in report
    assert "## 未命中与问题分析" in report
    assert "待人工填写：＿＿/2 = ＿＿%" in report, "没人评过时不能显示 0%，那是把未评当不合格"


def test_render_report_shows_the_verdict_once_reviewed() -> None:
    """评价回填走的是同一个渲染函数：那一栏必须从空格变成真数字，且带上评价人。"""
    rows = _rows()
    rows[0]["review_ok"] = True
    rows[0]["review_comment"] = "结论与片段一致"
    rows[0]["reviewed_at"] = datetime(2026, 10, 30, 9, 30)
    rows[0]["reviewed_by"] = 7
    report = render_report(
        _STATS, rows, k=5, sweep=[3, 5], generate=True, ran_at=datetime(2026, 10, 29, 22, 10)
    )
    assert "1/2 = 50%（尚有 1 题未评）" in report
    assert "✅ 有依据（2026-10-30 09:30，评价人 用户 7）　备注：结论与片段一致" in report
    assert "待评" in report, "没评的那题仍要留勾，否则看不出一轮评了几题"


def test_review_line_prefers_the_reviewer_name() -> None:
    """评价人显示姓名，取不到才退回 ID。

    报表是给不看代码的人核对的，"评价人 7" 他还得去用户表里数第七行；
    用户删掉时名字为空，这时必须退回 ID，不能把已填过的评价显示成没人评。
    """
    rows = _rows()
    rows[0].update(
        {
            "review_ok": True,
            "reviewed_at": datetime(2026, 10, 30, 9, 30),
            "reviewed_by": 7,
            "reviewed_by_name": "李调度",
        }
    )
    report = render_report(_STATS, rows, k=5, sweep=[3, 5], generate=True)
    assert "评价人 李调度" in report


def test_report_running_time_uses_the_run_not_the_clock() -> None:
    """回填评价会重渲染历史那一次的报表：运行时间取跑批登记时刻，不能写成"刚刚"。"""
    report = render_report(
        _STATS, _rows(), k=5, sweep=[3, 5], generate=True, ran_at=datetime(2026, 10, 29, 22, 10)
    )
    assert "- 运行时间：2026-10-29 22:10" in report


def test_render_report_marks_retrieval_only_runs() -> None:
    report = render_report(_STATS, _rows(), k=5, sweep=[3, 5], generate=False)
    assert "--retrieval-only" in report
    assert "本轮只测召回" in report


def test_render_report_names_the_case_table_as_the_source() -> None:
    """题面来自 t_kb_eval_case，报表要说清用的是快照而不是当前用例。

    否则改了关键词再翻旧报表，会以为那一次的命中是照着新关键词判的。
    """
    report = render_report(_STATS, _rows(), k=5, sweep=[3, 5], generate=True)
    assert "t_kb_eval_case" in report
    assert "本记录用的是当时的快照" in report


# ------------------------------------------------------------------ 问题集契约
def test_default_question_set_is_loadable_and_well_formed() -> None:
    """评估页依赖这个文件的结构：字段名漂一漂，跑批就会在第二题炸。"""
    data = load_question_set(DEFAULT_SET_PATH)
    questions = data["questions"]
    assert len(questions) >= 10
    for item in questions:
        assert item["id"] and item["question"]
        assert item["kind"] in {"direct", "paraphrase", "uncovered"}
        if item["kind"] != "uncovered":
            assert item.get("expect_keywords"), "可回答题必须给出预期依据关键词"


def test_load_question_set_reports_the_path_when_broken(tmp_path: Path) -> None:
    missing = tmp_path / "nope.json"
    with pytest.raises(ServiceUnavailableError, match="不存在"):
        load_question_set(missing)

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ServiceUnavailableError, match="合法 JSON"):
        load_question_set(bad)

    empty = tmp_path / "empty.json"
    empty.write_text('{"questions": []}', encoding="utf-8")
    with pytest.raises(ServiceUnavailableError, match="没有任何题目"):
        load_question_set(empty)


# ------------------------------------------------------------------ 用例入参与映射
def _case_in(**overrides: Any) -> KbEvalCaseIn:
    payload = {
        "case_no": "Q90",
        "kind": "direct",
        "question": "测试题干",
        "expect_keywords": ["东数西算"],
    }
    return KbEvalCaseIn(**{**payload, **overrides})


def test_case_no_rules() -> None:
    """题号是结果表指代一道题的唯一键，字面量必须收得住，否则会写出两条同号的历史。"""
    assert _case_in(case_no="Q3").case_no == "Q3"
    assert _case_in(case_no="R-2026_1").case_no == "R-2026_1"
    for bad in ("Q 3", "-Q3", "题1", "@Q1"):
        with pytest.raises(ValidationError, match="题号"):
            _case_in(case_no=bad)
    with pytest.raises(ValidationError):
        _case_in(case_no="Q" * 17)


def test_keywords_are_trimmed_deduped_and_bounded() -> None:
    """关键词先去空白再去重：重复词不影响判定，但会让报表里那一长串 `kw` 骗人。"""
    case = _case_in(expect_keywords=[" 东数西算 ", "东数西算", "FastAPI"])
    assert case.expect_keywords == ["东数西算", "FastAPI"]
    assert _case_in(expect_keywords=["x" * 64]).expect_keywords
    with pytest.raises(ValidationError, match="64"):
        _case_in(expect_keywords=["x" * 65])


def test_answerable_case_must_carry_keywords_but_uncovered_need_not() -> None:
    """命中判定只看召回片段是否含关键词。可回答题不给关键词＝这题永远判未命中，
    命中率会被压成一个假数字，所以必须在入参层挡住；未覆盖题反过来不该有依据词。"""
    assert _case_in(kind="uncovered", expect_keywords=[]).expect_keywords == []
    for kind in ("direct", "paraphrase"):
        with pytest.raises(ValidationError, match="关键词"):
            _case_in(kind=kind, expect_keywords=[])


def test_case_payload_uses_id_as_the_case_number_key() -> None:
    """题号在 evaluate()、报表和结果表里都从 ``id`` 这一个键取，映射只此一处。"""
    payload = case_payload(
        KbEvalCase(
            case_no="Q7",
            kind="paraphrase",
            question="换个说法的题干",
            expected_knowledge="知识点：X",
            expect_keywords=["排队"],
            expect_mode="all",
            review_note="核对要点",
        )
    )
    assert payload["id"] == "Q7"
    assert payload["kind"] == "paraphrase"
    assert payload["expect_keywords"] == ["排队"]
    assert payload["review_note"] == "核对要点"


def test_run_item_maps_to_a_report_row() -> None:
    """结果行 → metrics/render_report 那种字典：字段名对不上，重算出来的报表就是空的。"""
    item = KbEvalRunItem(
        run_id=1,
        case_no="Q2",
        kind="direct",
        question="后端和前端分别用了什么技术栈？",
        expected_knowledge="知识点：技术选型",
        expect_keywords=["FastAPI", "Vue3"],
        expect_mode="all",
        review_note="两个技术名都要出现",
        hit=False,
        recall_by_k={"3": False, "5": False},
        retrieved=[],
        answer="答非所问。",
        draft_leaks=["/api/v1/kb/ask"],
        elapsed_ms=120,
        review_ok=True,
        reviewed_by=7,
    )
    row = _row_dict(item)
    assert row["id"] == "Q2"
    assert row["review_ok"] is True and row["reviewed_by"] == 7
    assert row["reviewed_at"] is None, "未落库的行走在这里是 None，不能凭空造一个时刻"
    out = KbEvalRunOut(
        run_id="abc123",
        status="running",
        k=5,
        k_sweep=[3, 5],
        generate=True,
        write_file=False,
        created_at=datetime(2026, 10, 30, 9, 0),
        total=10,
        done=2,
        current="Q3",
    )
    assert out.rows == [] and out.summary is None
    assert out.status == "running" and out.current == "Q3"


# ------------------------------------------------------------------ 进程内那把锁
@pytest.fixture(autouse=True)
def _clean_lock(monkeypatch: pytest.MonkeyPatch) -> Any:
    """清锁，并把"起后台任务"换成丢弃协程。

    测试里没有引擎，``_execute`` 一起手就失败；留着它只会让每个用例结尾多一条
    "评估 abc123 起不了会话"的错误日志，看起来像功能坏了。
    """

    def _drop(coro: Any) -> None:
        coro.close()

    monkeypatch.setattr(kb_eval_runner, "_spawn", _drop)
    kb_eval_runner.reset()
    yield
    kb_eval_runner.reset()


class _Ledger:
    """只用来把 start() 的分支跑出来：登记要么成功交回题面，要么抛出既有异常。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        self._error = error

    async def prepare_run(self, **_: Any) -> tuple[Any, list[dict[str, Any]]]:
        if self._error is not None:
            raise self._error

        class _Run:
            run_no = "abc123"

        return _Run(), [{"id": "Q1"}]

    async def run_detail(self, run_no: str) -> Any:  # pragma: no cover - start() 不用它
        return run_no


async def test_start_returns_the_run_and_holds_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """登记成功之后锁上必须是这个任务号：页面轮询和历史列表都靠它认自己那一次。"""
    spawned: list[str] = []

    def _capture(coro: Any) -> None:
        # 不去真的起任务（没有引擎，_execute 会立刻失败并把锁放开），只记下调用过
        spawned.append("spawned")
        coro.close()

    monkeypatch.setattr(kb_eval_runner, "_spawn", _capture)
    run_no, payloads = await kb_eval_runner.start(
        _Ledger(), k=5, k_sweep=[3], generate=False, write_file=False
    )
    assert run_no == "abc123" and payloads == [{"id": "Q1"}]
    assert spawned == ["spawned"]
    assert kb_eval_runner.active_run_no() == "abc123"


async def test_second_start_is_refused_while_the_first_is_registering() -> None:
    """检查与占位之间必须没有任何 await。

    有的话两个并发请求会双双通过"没人在线上"这一步，一起往表里写两条 running，
    然后同时开始花生成端的钱——而那正是这把锁存在的唯一理由。
    """
    gate = asyncio.Event()

    class _SlowLedger(_Ledger):
        async def prepare_run(self, **_: Any) -> tuple[Any, list[dict[str, Any]]]:
            await gate.wait()
            return await super().prepare_run()

    first = asyncio.create_task(
        kb_eval_runner.start(_SlowLedger(), k=5, k_sweep=[3], generate=False, write_file=False)
    )
    await asyncio.sleep(0)  # 让 first 跑到 gate 上挂住，此时锁里是占位符
    with pytest.raises(ConflictError, match="已有评估任务"):
        await kb_eval_runner.start(_Ledger(), k=5, k_sweep=[3], generate=False, write_file=False)
    gate.set()
    assert (await first)[0] == "abc123"


async def test_start_rejects_a_second_run_while_one_is_running() -> None:
    """并发的两次跑批只会互相排队并把 token 费用翻倍，直接拒绝比排队诚实。"""
    kb_eval_runner._RUNNING = "busy"  # noqa: SLF001 有意注入状态
    with pytest.raises(ConflictError, match="已有评估任务"):
        await kb_eval_runner.start(_Ledger(), k=5, k_sweep=[3], generate=False, write_file=False)


async def test_start_releases_the_lock_when_registration_fails() -> None:
    """题面读不出来时不能把 "（新任务正在登记）" 永久留在锁上。

    留着的后果是：此后每次发起都被一句"已有评估任务在跑"顶回来，而表里一条 running
    都没有——没人知道该重启还是该删数据。
    """
    with pytest.raises(ServiceUnavailableError, match="空"):
        await kb_eval_runner.start(
            _Ledger(error=ServiceUnavailableError("评估用例表是空的")),
            k=5,
            k_sweep=[3],
            generate=False,
            write_file=False,
        )
    assert kb_eval_runner.active_run_no() is None
    run_no, _ = await kb_eval_runner.start(
        _Ledger(), k=5, k_sweep=[3], generate=False, write_file=False
    )
    assert run_no == "abc123"


async def test_evaluate_skips_generation_when_nothing_was_retrieved() -> None:
    """召回为空时不调模型——与线上 KbService.ask 同一口径，省一次计费也不给编造留口子。"""

    class _NoHitsService:
        async def stats(self) -> Any:
            class _S:
                def model_dump(self) -> dict[str, Any]:
                    return {}

            return _S()

        async def retrieve(self, query: str, top_k: int, document_id: Any) -> tuple[list, dict]:
            return [], {}

    calls: list[int] = []

    class _Llm:
        model = "qwen-plus"

        async def chat(self, messages: list[dict[str, str]]) -> str:
            calls.append(1)
            return "不该被调用"

    questions = [{"id": "Q1", "kind": "uncovered", "question": "资料里没有的问题"}]
    stats, rows = await evaluate(
        _NoHitsService(),  # type: ignore[arg-type]
        questions,
        k=5,
        sweep=[3, 5],
        generate=True,
        llm=_Llm(),  # type: ignore[arg-type]
    )
    assert calls == []
    assert rows[0]["answer"] == "知识库中没有检索到相关内容，无法回答。"
    assert stats == {}


async def test_evaluate_calls_on_row_once_per_question_in_order() -> None:
    """进度回调是落库的唯一时机：少一次就少一题结果，顺序错了 current 题号会说谎。

    ``done`` 从 1 开始数（第 1 题跑完 = done 1），台账用它决定"下一题是谁"，
    偏移一格的结果是崩掉之后报表上写着死在 Q2、其实 Q2 已经跑完了。
    """

    class _NoHitsService:
        async def stats(self) -> Any:
            class _S:
                def model_dump(self) -> dict[str, Any]:
                    return {}

            return _S()

        async def retrieve(self, query: str, top_k: int, document_id: Any) -> tuple[list, dict]:
            return [], {}

    seen: list[tuple[int, int, str]] = []

    async def _collect(done: int, total: int, row: dict[str, Any]) -> None:
        seen.append((done, total, row["id"]))

    await evaluate(
        _NoHitsService(),  # type: ignore[arg-type]
        [
            {"id": "Q1", "kind": "uncovered", "question": "第一题"},
            {"id": "Q2", "kind": "uncovered", "question": "第二题"},
        ],
        k=5,
        sweep=[3],
        generate=False,
        on_row=_collect,
    )
    assert seen == [(1, 2, "Q1"), (2, 2, "Q2")]


def test_eval_write_routes_registered() -> None:
    """用例增删改、评价回填与对比这三组路由都得在册，前端点了不能拿 404。"""
    from app.main import app as fastapi_app

    paths = fastapi_app.openapi()["paths"]
    assert {"get", "post"} <= set(paths.get("/api/v1/kb/eval/cases", {}))
    assert {"put", "delete"} <= set(paths.get("/api/v1/kb/eval/cases/{case_id}", {}))
    assert "put" in paths.get("/api/v1/kb/eval/items/{item_id}/review", {})
    assert "get" in paths.get("/api/v1/kb/eval/compare", {})
    assert {"post", "get"} <= set(paths.get("/api/v1/kb/evaluate", {}))
    assert "get" in paths.get("/api/v1/kb/evaluate/{run_id}", {})
