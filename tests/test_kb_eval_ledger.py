"""评估台账（用例 / 跑批结果 / 人工评价 / 两次运行对比）的集成测试。

连真库跑，口径与 tests/test_mandatory_items.py 一致（``ai_cloud_test`` + 唯一题号）。
这里钉住四件纯函数验不了的事：

1. **题号不可改**。历史结果按题号指代一道题，改了号等于把上一轮的成绩记到别的题上；
2. **逐题行存的是快照**。用例改了题干之后，已经跑完的那些行必须还是当时那道题，
   否则"改一个关键词让上周的命中率变高"这类问题查不出来；
3. **评价回填要带动指标与报表**。报表里"有依据的回答比例"那一栏从空格变成数字，
   靠的是服务层用同一套 ``metrics()`` 重算，不是页面自己拼的；
4. **对比按题号对齐，缺题不丢行**。一轮有、另一轮没有的题要留在表上（另一侧为空），
   删掉就等于把"新加的题上一轮没跑过"这件事藏起来。

跑批本体（真的检索 + 生成）不在这里，那需要 Ollama 与百炼密钥，由页面实跑负责；
这里直接往表里插一条已收尾的运行，验的是读、评、比这三条路径。
"""

from __future__ import annotations

import asyncio
import re
import uuid
from typing import Any

from app.db.uow import UnitOfWork
from app.models.kb_eval_case import KbEvalCase
from app.models.kb_eval_run import KbEvalRun
from app.models.kb_eval_run_item import KbEvalRunItem
from app.schemas.kb import KbEvalCaseIn
from app.services.kb_eval import metrics, render_report
from app.services.kb_eval_ledger import KbEvalLedgerService
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from tests.test_mandatory_items import (  # noqa: F401
    TEST_ASYNC_URL,
    admin,
    client,
    code,
    login,
    payload_of,
    schema,
)

_PREFIX = "/api/v1"
PW = "ITest#Eval-2026"

# render_report 会读这几项：缺一个键回填评价时就会在 KeyError 上失败，
# 而症状是"点了评价按钮报表没变"，看不出跟语料台账快照有关
_STATS = {
    "document_total": 2,
    "document_ready": 2,
    "chunk_total": 40,
    "vector_count": 40,
    "embedding_model": "bge-m3",
    "embedding_dim": 1024,
    "llm_model": "qwen-plus",
}


def _case_no() -> str:
    """题号上限 16 位且必须以字母数字开头，``code()`` 那种 itest-xxx-yyy 正好超。"""
    return f"IT{uuid.uuid4().hex[:10]}"


def _case_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "case_no": _case_no(),
        "kind": "direct",
        "question": "平台的技术选型是什么？",
        "expected_knowledge": "知识点：技术架构",
        "expect_keywords": ["FastAPI"],
        "expect_mode": "any",
        "review_note": "核对首节",
    }
    return {**payload, **overrides}


def _create_case(client: TestClient, admin: dict[str, str], **overrides: Any) -> dict[str, Any]:
    return payload_of(
        client.post(f"{_PREFIX}/kb/eval/cases", json=_case_payload(**overrides), headers=admin)
    )


def _new_user(client: TestClient, admin: dict[str, str], role: str) -> dict[str, str]:
    username = code(role)
    payload_of(
        client.post(
            f"{_PREFIX}/users",
            json={
                "username": username,
                "password": PW,
                "real_name": f"评估用例{role}",
                "role": role,
            },
            headers=admin,
        )
    )
    return login(client, username, PW)


def _run_async(work: Any) -> Any:
    """在测试库上开一条独立会话跑一段异步代码（与 test_mandatory_items 同法）。"""

    async def main() -> Any:
        engine: AsyncEngine = create_async_engine(TEST_ASYNC_URL, poolclass=NullPool)
        try:
            factory = async_sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
            async with factory() as session:
                return await work(UnitOfWork(session))
        finally:
            await engine.dispose()

    return asyncio.run(main())


def _item(case_no: str, answer: str | None = None, question: str | None = None) -> dict[str, Any]:
    """一条逐题结果，形状与 ``evaluate()`` 产出的行字典完全一致。

    同一份字典既写进 t_kb_eval_run_item 又用来算 summary/report，
    这样"插进去的"和"算出来的"不会因为是两份数据而先在这里对不上。
    """
    kind = "uncovered" if answer and "没有" in answer else "direct"
    return {
        "id": case_no,
        "kind": kind,
        "question": question or f"{case_no} 的题干",
        "expected_knowledge": "知识点：X",
        "expect_keywords": ["FastAPI"],
        "expect_mode": "any",
        "review_note": "核对要点",
        "hit": answer is not None,
        "recall_by_k": {"3": answer is not None, "5": answer is not None},
        "retrieved": [],
        "answer": answer,
        "draft_leaks": [],
        "elapsed_ms": 120,
    }


def _make_run(
    *,
    status: str = "succeeded",
    generate: bool = True,
    items: list[tuple[Any, ...]] | None = None,
) -> str:
    """插一条运行和它的逐题行，返回任务号。

    ``items`` 收 ``(题号, 回答[, 题干])``，回答为 None 表示这一轮只测了召回。

    直接写库而不是调 ``POST /kb/evaluate``：那条路要起 Chroma、Ollama 和百炼密钥，
    而这几条用例关心的是收尾之后的读、评、比。
    """
    rows = [_item(*pair) for pair in (items or [("Q1", "东数西算工程。")])]
    run_no = uuid.uuid4().hex[:12]

    async def work(uow: UnitOfWork) -> None:
        run = KbEvalRun(
            run_no=run_no,
            status=status,
            k=5,
            k_sweep=[3, 5],
            generate=generate,
            write_file=False,
            total=len(rows),
            done=len(rows) if status == "succeeded" else 0,
            stats=dict(_STATS),
        )
        run = await uow.kb_eval_runs.add(run)  # add() 已 flush，这里能拿到自增 id
        for row in rows:
            await uow.kb_eval_run_items.add(
                KbEvalRunItem(
                    run_id=run.id,
                    case_no=row["id"],
                    kind=row["kind"],
                    question=row["question"],
                    expected_knowledge=row["expected_knowledge"],
                    expect_keywords=list(row["expect_keywords"]),
                    expect_mode=row["expect_mode"],
                    review_note=row["review_note"],
                    hit=row["hit"],
                    recall_by_k=dict(row["recall_by_k"]),
                    retrieved=[],
                    answer=row["answer"],
                    draft_leaks=[],
                    elapsed_ms=row["elapsed_ms"],
                )
            )
        if status == "succeeded":
            run.summary = metrics(rows, k=5, sweep=[3, 5])
            run.report = render_report(_STATS, rows, k=5, sweep=[3, 5], generate=generate)
        await uow.commit()

    _run_async(work)
    return run_no


# ----------------------------- 用例 CRUD -----------------------------
def test_case_crud_roundtrip(client: TestClient, admin: dict[str, str]) -> None:
    created = _create_case(client, admin)
    assert created["case_no"]
    listed = payload_of(client.get(f"{_PREFIX}/kb/eval/cases", headers=admin))
    assert [row["case_no"] for row in listed].count(created["case_no"]) == 1

    updated = payload_of(
        client.put(
            f"{_PREFIX}/kb/eval/cases/{created['id']}",
            json=_case_payload(case_no=created["case_no"], question="换成第二问法？"),
            headers=admin,
        )
    )
    assert updated["question"] == "换成第二问法？"

    deleted = client.delete(f"{_PREFIX}/kb/eval/cases/{created['id']}", headers=admin)
    assert deleted.status_code == 200, deleted.text
    listed = payload_of(client.get(f"{_PREFIX}/kb/eval/cases", headers=admin))
    assert created["case_no"] not in [row["case_no"] for row in listed]


def test_duplicate_case_no_is_rejected(client: TestClient, admin: dict[str, str]) -> None:
    """同号两道题会让结果表的 (run_id, case_no) 唯一键失效，历史归属就分不清了。"""
    created = _create_case(client, admin)
    response = client.post(
        f"{_PREFIX}/kb/eval/cases", json=_case_payload(case_no=created["case_no"]), headers=admin
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == 10009
    assert "题号" in response.json()["message"]


def test_case_no_is_immutable(client: TestClient, admin: dict[str, str]) -> None:
    created = _create_case(client, admin)
    response = client.put(
        f"{_PREFIX}/kb/eval/cases/{created['id']}",
        json=_case_payload(case_no=_case_no(), question="改了题号也改了问法"),
        headers=admin,
    )
    assert response.status_code == 422, response.text
    assert "题号不可修改" in response.json()["message"]
    # 被拒的这一次不能留下半个改动：整条 PUT 是一个事务
    still = payload_of(client.get(f"{_PREFIX}/kb/eval/cases", headers=admin))
    row = next(item for item in still if item["id"] == created["id"])
    assert row["case_no"] == created["case_no"] and row["question"] == created["question"]


def test_answerable_case_requires_keywords(client: TestClient, admin: dict[str, str]) -> None:
    """可回答题不给判定关键词＝这道题永远判未命中，会把命中率压成假数字。"""
    response = client.post(
        f"{_PREFIX}/kb/eval/cases", json=_case_payload(expect_keywords=[]), headers=admin
    )
    assert response.status_code == 422, response.text
    assert (
        payload_of(
            client.post(
                f"{_PREFIX}/kb/eval/cases",
                json=_case_payload(kind="uncovered", expect_keywords=[]),
                headers=admin,
            )
        )["kind"]
        == "uncovered"
    ), "未覆盖题反过来不该有依据词，必须放行"


def test_keyword_filter_and_kind_filter_on_cases(client: TestClient, admin: dict[str, str]) -> None:
    """keyword 命中题号/题干/预期依据三列；kind 是题型过滤。

    标记串里带上本题自己的题号，否则上一轮留下的同题干行会让"只该出一条"这件事永远红。
    """
    case_no = _case_no()
    _create_case(client, admin, case_no=case_no, question=f"题干里带 {case_no} 这个独一标记")
    hits = payload_of(
        client.get(f"{_PREFIX}/kb/eval/cases", params={"keyword": case_no}, headers=admin)
    )
    assert [row["case_no"] for row in hits] == [case_no]
    paraphrases = payload_of(
        client.get(f"{_PREFIX}/kb/eval/cases", params={"kind": "paraphrase"}, headers=admin)
    )
    assert all(row["kind"] == "paraphrase" for row in paraphrases)
    assert case_no not in [row["case_no"] for row in paraphrases]


def test_case_permission_matrix(client: TestClient, admin: dict[str, str]) -> None:
    """读要 kb:view（调度员也要能看本轮考了什么题），写要 kb:manage。"""
    scheduler = _new_user(client, admin, "scheduler")
    customer = _new_user(client, admin, "customer")
    assert client.get(f"{_PREFIX}/kb/eval/cases", headers=scheduler).status_code == 200
    response = client.post(f"{_PREFIX}/kb/eval/cases", json=_case_payload(), headers=scheduler)
    assert response.status_code == 403, response.text
    assert response.json()["code"] == 10003
    # 客户角色连 kb:view 都没有：整条 /kb 路由都在门外
    assert client.get(f"{_PREFIX}/kb/eval/cases", headers=customer).status_code == 403


# ----------------------------- 跑批结果落库 -----------------------------
def test_run_detail_exposes_snapshot_and_item_id(client: TestClient, admin: dict[str, str]) -> None:
    run_no = _make_run(items=[("Q1", "东数西算工程。"), ("Q2", None)])
    data = payload_of(client.get(f"{_PREFIX}/kb/evaluate/{run_no}", headers=admin))
    assert data["status"] == "succeeded"
    assert data["done"] == data["total"] == 2
    assert [row["id"] for row in data["rows"]] == ["Q1", "Q2"]
    assert all(row["item_id"] for row in data["rows"]), "评价接口要用行 ID，给不出来前端就是 404"
    assert data["rows"][1]["answer"] is None, "只测召回的那题没有回答，前端据此决定要不要出回答栏"
    assert data["summary"]["review_done"] == 0


def test_run_no_used_as_external_key(client: TestClient, admin: dict[str, str]) -> None:
    """对外的任务号是 run_no 那串 12 位，不是自增 id：前端与报表里出现的都该是它。"""
    run_no = _make_run()
    listed = payload_of(client.get(f"{_PREFIX}/kb/evaluate", params={"limit": 5}, headers=admin))
    assert run_no in [row["run_id"] for row in listed]
    missing = client.get(f"{_PREFIX}/kb/evaluate/nope", headers=admin)
    assert missing.status_code == 404
    assert missing.json()["code"] == 10004


# ----------------------------- 人工评价 -----------------------------
def test_review_backfills_summary_and_report(client: TestClient, admin: dict[str, str]) -> None:
    run_no = _make_run(items=[("Q1", "东数西算工程。"), ("Q2", "另一种说法。")])
    rows = payload_of(client.get(f"{_PREFIX}/kb/evaluate/{run_no}", headers=admin))["rows"]
    item_id = rows[0]["item_id"]

    reviewed = payload_of(
        client.put(
            f"{_PREFIX}/kb/eval/items/{item_id}/review",
            json={"review_ok": True, "review_comment": "结论与片段逐字一致"},
            headers=admin,
        )
    )
    assert reviewed["review_ok"] is True
    assert reviewed["reviewed_by"], "评价必须留下是谁评的，否则出了争议没人认领"
    assert reviewed["reviewed_by_name"] == "集成测试管理员", "页面要直接说得出是谁评的"
    assert reviewed["reviewed_at"]

    data = payload_of(client.get(f"{_PREFIX}/kb/evaluate/{run_no}", headers=admin))
    assert data["summary"]["review_total"] == 2
    assert data["summary"]["review_done"] == 1
    assert data["summary"]["review_ok"] == 1
    assert "1/2 = 50%（尚有 1 题未评）" in data["report"], "指标栏必须由 metrics 重算出来"
    assert "结论与片段逐字一致" in data["report"]
    assert "评价人 集成测试管理员" in data["report"], "报表里也不能只留一个用户 ID"
    assert "待评" in data["report"], "没评的那题仍要留勾"


def test_review_recalc_does_not_move_the_running_time(
    client: TestClient, admin: dict[str, str]
) -> None:
    """回填评价会重渲染那份报表，运行时间仍是当初登记的时刻。"""
    run_no = _make_run()
    before = payload_of(client.get(f"{_PREFIX}/kb/evaluate/{run_no}", headers=admin))
    stamp = re.search(r"- 运行时间：([\d-]+ [\d:]+)", before["report"])
    assert stamp, before["report"][:400]
    item_id = before["rows"][0]["item_id"]
    payload_of(
        client.put(
            f"{_PREFIX}/kb/eval/items/{item_id}/review",
            json={"review_ok": False, "review_comment": "答非所问"},
            headers=admin,
        )
    )
    after = payload_of(client.get(f"{_PREFIX}/kb/evaluate/{run_no}", headers=admin))
    recheck = re.search(r"- 运行时间：([\d-]+ [\d:]+)", after["report"])
    assert recheck and recheck.group(1) == stamp.group(1), "历史那一次的运行时间不能被改写成刚刚"


def test_review_can_be_revoked(client: TestClient, admin: dict[str, str]) -> None:
    run_no = _make_run()
    item_id = payload_of(client.get(f"{_PREFIX}/kb/evaluate/{run_no}", headers=admin))["rows"][0][
        "item_id"
    ]
    payload_of(
        client.put(
            f"{_PREFIX}/kb/eval/items/{item_id}/review",
            json={"review_ok": True, "review_comment": "先记一个"},
            headers=admin,
        )
    )
    cleared = payload_of(
        client.put(
            f"{_PREFIX}/kb/eval/items/{item_id}/review",
            json={"review_ok": None},
            headers=admin,
        )
    )
    assert cleared["review_ok"] is None
    assert cleared["review_comment"] is None and cleared["reviewed_by"] is None
    data = payload_of(client.get(f"{_PREFIX}/kb/evaluate/{run_no}", headers=admin))
    assert data["summary"]["review_done"] == 0
    assert "待人工填写：＿＿/1 = ＿＿%" in data["report"], "撤销之后不能留着半截数字"


def test_retrieval_only_row_refuses_a_review(client: TestClient, admin: dict[str, str]) -> None:
    """没有回答的行不能评"回答有没有依据"：那会把只测召回的轮次统计成有质量结论。"""
    run_no = _make_run(generate=False, items=(("Q1", None),))
    item_id = payload_of(client.get(f"{_PREFIX}/kb/evaluate/{run_no}", headers=admin))["rows"][0][
        "item_id"
    ]
    response = client.put(
        f"{_PREFIX}/kb/eval/items/{item_id}/review",
        json={"review_ok": True},
        headers=admin,
    )
    assert response.status_code == 422, response.text
    assert "只测" in response.json()["message"]


def test_review_is_manage_only(client: TestClient, admin: dict[str, str]) -> None:
    run_no = _make_run()
    item_id = payload_of(client.get(f"{_PREFIX}/kb/evaluate/{run_no}", headers=admin))["rows"][0][
        "item_id"
    ]
    scheduler = _new_user(client, admin, "scheduler")
    response = client.put(
        f"{_PREFIX}/kb/eval/items/{item_id}/review",
        json={"review_ok": True},
        headers=scheduler,
    )
    assert response.status_code == 403, response.text


def test_review_of_unknown_item_is_404(client: TestClient, admin: dict[str, str]) -> None:
    response = client.put(
        f"{_PREFIX}/kb/eval/items/99999999/review", json={"review_ok": True}, headers=admin
    )
    assert response.status_code == 404
    assert response.json()["code"] == 10004


# ----------------------------- 两次运行对比 -----------------------------
def test_compare_aligns_by_case_no_and_keeps_missing_side(
    client: TestClient, admin: dict[str, str]
) -> None:
    left = _make_run(items=(("Q1", "答一。"), ("Q2", "答二。")))
    right = _make_run(items=(("Q1", "答一。"), ("Q3", None)))
    data = payload_of(
        client.get(
            f"{_PREFIX}/kb/eval/compare", params={"left": left, "right": right}, headers=admin
        )
    )
    assert [row["case_no"] for row in data["rows"]] == ["Q1", "Q2", "Q3"]
    assert data["left"]["run_id"] == left and data["right"]["run_id"] == right
    q2 = next(row for row in data["rows"] if row["case_no"] == "Q2")
    q3 = next(row for row in data["rows"] if row["case_no"] == "Q3")
    assert q2["right"] is None, "上一轮没这道题，右侧留空而不是把这行删掉"
    assert q3["left"] is None


def test_compare_shows_the_question_as_it_was_then(
    client: TestClient, admin: dict[str, str]
) -> None:
    """两侧各带自己的题干快照。

    用例改了问法之后，"命中率为什么变了"只能从两份题干看出来；
    如果对比返回的是当前用例，那一次的运行就被事后改写过了。
    """
    case_no = _case_no()
    _create_case(client, admin, case_no=case_no, question="老问法是什么？")
    left = _make_run(items=[(case_no, "答。", "老问法是什么？")])
    right = _make_run(items=[(case_no, "答。", "新问法是什么？")])
    data = payload_of(
        client.get(
            f"{_PREFIX}/kb/eval/compare", params={"left": left, "right": right}, headers=admin
        )
    )
    row = next(item for item in data["rows"] if item["case_no"] == case_no)
    assert row["left"]["question"] == "老问法是什么？"
    assert row["right"]["question"] == "新问法是什么？"


def test_compare_rejects_unknown_run(client: TestClient, admin: dict[str, str]) -> None:
    left = _make_run()
    response = client.get(
        f"{_PREFIX}/kb/eval/compare", params={"left": left, "right": "deadbeef1234"}, headers=admin
    )
    assert response.status_code == 404
    assert "不存在" in response.json()["message"]


# ----------------------------- 启动收尾与种子 -----------------------------
def test_stale_running_row_is_marked_interrupted(client: TestClient, admin: dict[str, str]) -> None:
    """上个进程留下的 running 行必须在启动时被判成中断。

    不收尾的话，历史列表会永远挂着一条"跑批中 3/10"，而它对应的进程早就没了——
    页面会让人一直等一个永远不会来的结果。
    """
    run_no = _make_run(status="running", items=(("Q1", "答。"),))
    assert payload_of(client.get(f"{_PREFIX}/kb/evaluate/{run_no}", headers=admin))["status"] == (
        "running"
    )

    async def work(uow: UnitOfWork) -> int:
        return await KbEvalLedgerService(uow).reconcile_interrupted()

    assert _run_async(work) >= 1
    data = payload_of(client.get(f"{_PREFIX}/kb/evaluate/{run_no}", headers=admin))
    assert data["status"] == "failed"
    assert "重启" in data["error"]
    assert data["done"] == 0, "已跑完的题仍留在结果表里，进度不跟着清"


def test_seed_cases_is_idempotent_and_never_touches_existing_rows() -> None:
    """重跑种子不能盖掉管理员在页面上改过的题面——那是线上唯一的题面真相。"""
    case_no = _case_no()
    payload = KbEvalCaseIn(
        case_no=case_no, kind="direct", question="初始题干", expect_keywords=["X"]
    )

    async def work(uow: UnitOfWork) -> tuple[dict[str, int], dict[str, int], str]:
        ledger = KbEvalLedgerService(uow)
        first = await ledger.seed_cases([payload])
        case = await uow.kb_eval_cases.get_by_case_no(case_no)
        case.question = "人工改过的题干"
        await uow.kb_eval_cases.add(case)
        await uow.commit()
        second = await ledger.seed_cases([payload])
        again = await uow.kb_eval_cases.get_by_case_no(case_no)
        return first, second, again.question

    first, second, question = _run_async(work)
    assert first == {"created": 1, "skipped": 0}
    assert second == {"created": 0, "skipped": 1}
    assert question == "人工改过的题干"


def test_seed_script_loads_the_shipped_question_set() -> None:
    """scripts/kb_eval_seed.py 的映射函数必须能吃下仓库里那份 JSON。

    新环境只有这一条路把题灌进表；JSON 字段一改而脚本没跟上，症状是页面报
    "评估用例表是空的"，看起来像功能坏了。
    """
    import importlib.util
    from pathlib import Path

    from app.services.kb_eval import DEFAULT_SET_PATH, load_question_set

    path = Path(__file__).resolve().parents[1] / "scripts" / "kb_eval_seed.py"
    spec = importlib.util.spec_from_file_location("kb_eval_seed", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cases = module._cases(load_question_set(DEFAULT_SET_PATH))  # noqa: SLF001
    assert len(cases) >= 10
    assert [case.case_no for case in cases][:3] == ["Q1", "Q2", "Q3"]
    assert all(case.question and case.case_no for case in cases)
    assert sum(1 for case in cases if case.kind == "uncovered") == 5
    assert sum(1 for case in cases if case.expect_parts) == 4, (
        "分项判定题是难题集的一部分，JSON 里丢了它们，跨小节题就又会全部记 0 分"
    )


def test_default_question_set_and_case_table_agree_on_fields() -> None:
    """题面字段名是 JSON、用例表、evaluate() 三方共用的契约，改一处就要改三处。"""
    fields = set(KbEvalCase.__table__.columns.keys()) - {"id", "created_at", "updated_at"}
    assert fields == {
        "case_no",
        "kind",
        "question",
        "expected_knowledge",
        "expect_keywords",
        "expect_mode",
        "expect_parts",
        "review_note",
    }
    assert fields - {"case_no"} <= set(KbEvalCaseIn.model_fields)


def test_run_item_table_has_no_case_foreign_key() -> None:
    """结果行不引用用例 ID 是有意的设计：外键会让"跑批正跑到 Q3 时删掉 Q3"变成一次插入失败。

    这条用结构钉住，改坏了会在测试里说清楚为什么，而不是让下一个人重新推理一遍。
    """
    fk_targets = {fk.column.table.name for fk in KbEvalRunItem.__table__.foreign_keys}
    assert "t_kb_eval_case" not in fk_targets
    assert {"t_kb_eval_run", "t_user"} <= fk_targets
    assert "case_id" not in KbEvalRunItem.__table__.columns
