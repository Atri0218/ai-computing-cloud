"""知识库（文档入库 + 检索 + 问答）单测：分块、清洗、向量化、向量库读写、生成端封装。

按 conftest 的约定不进 lifespan、不碰 MySQL：这些用例只验证纯逻辑、
Chroma 本地目录与 httpx 桩，能在没有 Ollama、没有百炼密钥的机器上稳定跑。
真实语义检索质量需要起 Ollama 后人工抽查，不能靠单测断言"相似"。
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from app.core.config import settings
from app.exceptions import (
    BusinessValidationError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.models.kb_document import KbDocument
from app.repositories.kb_chunk import ChunkRow
from app.schemas.kb import KbAskIn, KbIngestIn
from app.services.kb import KbService
from app.services.kb_chunking import (
    Chunk,
    Section,
    _hard_split,
    _pack_units,
    chunk_quality,
    clean_text,
    normalize_glyphs,
    split_sections,
)
from app.services.kb_embedding import EmbeddingClient
from app.services.kb_guard import API_MARKER, MENU_MARKER, SIZE_MARKER, sanitize_answer
from app.services.kb_hybrid import Bm25LexicalStore, rrf_fuse, tokenize
from app.services.kb_llm import (
    REWRITE_HISTORY_MESSAGES,
    REWRITE_MAX_LEN,
    LlmClient,
    Reference,
    build_context,
    build_messages,
    build_rewrite_messages,
    build_system_prompt,
    build_user_prompt,
    normalize_rewritten_query,
)
from app.services.kb_vector_store import ChromaVectorStore, VectorHit

# ---------------------------------------------------------------- 清洗与分块


def test_hybrid_tokenizer_keeps_exact_job_and_device_tokens() -> None:
    tokens = tokenize("查询 JOB20261109C95BB1 在 GPU-A02 上的告警规则")

    assert "job20261109c95bb1" in tokens
    assert "gpu-a02" in tokens
    assert "告警" in tokens


def test_rrf_fuses_rankings_and_preserves_both_source_ranks() -> None:
    vector_only = VectorHit(
        chunk_id="doc1c0",
        document_id=1,
        chunk_index=0,
        text="语义命中",
        similarity=0.91,
    )
    both = VectorHit(
        chunk_id="doc2c0",
        document_id=2,
        chunk_index=0,
        text="任务 JOB20261109C95BB1",
        similarity=0.78,
    )
    keyword_only = VectorHit(
        chunk_id="doc3c0",
        document_id=3,
        chunk_index=0,
        text="设备 GPU-A02",
        similarity=0.0,
        keyword_score=3.2,
    )

    fused = rrf_fuse(
        [vector_only, both],
        [keyword_only, both],
        top_k=3,
        rrf_k=60,
    )

    assert fused[0].chunk_id == "doc2c0"
    assert (fused[0].vector_rank, fused[0].keyword_rank) == (2, 2)
    assert fused[0].rrf_score > fused[1].rrf_score
    assert fused[0].text == "任务 JOB20261109C95BB1"


class _LexicalRepository:
    def __init__(self, rows: list[SimpleNamespace]) -> None:
        self.rows = rows

    async def lexical_signature(self):
        return tuple((row.id, row.document_id, None) for row in self.rows)

    async def list_for_lexical_index(self):
        return self.rows


async def test_bm25_exact_job_number_ranks_first() -> None:
    Bm25LexicalStore.clear_cache()
    uow = SimpleNamespace(
        kb_chunks=_LexicalRepository(
            [
                SimpleNamespace(
                    id=1,
                    document_id=1,
                    chunk_index=0,
                    content="任务排队时可以先检查资源池余量。",
                    page_no=None,
                    section_title="调度",
                ),
                SimpleNamespace(
                    id=2,
                    document_id=1,
                    chunk_index=1,
                    content="任务 JOB20261109C95BB1 当前处于暂停调度状态。",
                    page_no=None,
                    section_title="任务状态",
                ),
            ]
        )
    )

    hits = await Bm25LexicalStore().search(
        uow,
        "JOB20261109C95BB1",
        top_k=2,
    )

    assert hits
    assert hits[0].chunk_id == "doc1c1"
    assert hits[0].keyword_rank == 1
    assert hits[0].keyword_score and hits[0].keyword_score > 0


def test_normalize_glyphs_fixes_kangxi_radicals_but_keeps_chinese_punctuation() -> None:
    """PDF 把"力/心"抽成康熙部首（U+2F12/U+2F3C），不还原就搜不到；
    但整体 NFKC 会顺手把全角标点压成半角，所以只允许动部首区。"""
    raw = "算\u2f12与数据中\u2f3c心，运维：平台"
    fixed = normalize_glyphs(raw)
    assert "\u2f12" not in fixed and "\u2f3c" not in fixed
    assert "算力与数据中心" in fixed
    # 全角标点必须原样保留
    assert "，" in fixed and "：" in fixed


def test_clean_text_drops_page_numbers_and_zero_width_but_keeps_sentences() -> None:
    cleaned = clean_text("第一章 资源池化\u200b\n\n\n- 3 -\n这是正文句子。\n")
    assert "\u200b" not in cleaned
    assert "- 3 -" not in cleaned  # 页脚页码
    assert "这是正文句子。" in cleaned
    assert "\n\n\n" not in cleaned  # 连续空行被压掉


def test_split_sections_respects_size_bounds() -> None:
    text = "".join(f"第{i}句内容，讲述算力调度与能效治理的口径差异。\n" for i in range(120))
    chunks = split_sections([Section(text=text)], size=600, min_size=200, max_size=1000, overlap=80)
    assert chunks
    assert all(len(c.text) <= 1000 for c in chunks)
    # 除最后一块外，都不应短于 min_size（碎块会被并入相邻块）
    assert all(len(c.text) >= 200 for c in chunks[:-1])


def test_split_sections_loses_no_content() -> None:
    """分块只允许重叠、不允许丢句：任何原子句都必须出现在某个块里。"""
    sentences = [f"句子{i}说明一个独立要点。" for i in range(40)]
    text = "".join(sentences)
    chunks = split_sections([Section(text=text)], size=300, min_size=100, max_size=1000, overlap=50)
    merged = "".join(chunk.text for chunk in chunks)
    for sentence in sentences:
        assert sentence in merged


def test_chunks_do_not_cut_sentences_apart() -> None:
    """语义单元完整性：块边界必须落在句末标点之后。"""
    text = "算力设备纳管是第一步。资源池化调度是第二步。能效管理是第三步。"
    chunks = split_sections([Section(text=text)], size=20, min_size=10, max_size=100, overlap=0)
    for chunk in chunks:
        assert chunk.text[-1] in "。！？；.!?" or len(chunk.text) == len(text)


def test_hard_split_handles_punctuation_free_runaway_text() -> None:
    long = "能" * 2500
    pieces = _hard_split(long, 1000)
    assert all(len(p) <= 1000 for p in pieces)
    assert sum(len(p) for p in pieces) == 2500


def test_pack_units_always_makes_progress() -> None:
    """重叠回退不能把窗口卡死在同一位置（曾经是最容易写出死循环的地方）。"""
    units = ["句子一。", "句子二。", "句子三。", "句子四。"]
    packed = _pack_units(units, size=10, overlap=9)
    assert len(packed) >= 2
    assert packed[0].startswith(units[0])
    assert packed[-1].endswith(units[-1])
    merged = "".join(packed)
    for unit in units:
        assert unit in merged
    # 重叠是"同一句出现在相邻两块"，不是把同一块原样重复输出
    assert packed[0] != packed[1]


def test_split_sections_rejects_impossible_config() -> None:
    with pytest.raises(BusinessValidationError):
        split_sections([Section(text="句子。")], size=1000, max_size=800)
    with pytest.raises(BusinessValidationError):
        split_sections([Section(text="句子。")], size=300, overlap=300)


# ------------------------------------------------------------------ 向量化


def _recording_transport(
    response_payload: dict,
) -> tuple[httpx.MockTransport, list[dict]]:
    """MockTransport 不暴露自己的 handler，所以把录到的请求体外置成列表返回。"""
    recorded: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append(json.loads(request.content.decode()))
        return httpx.Response(200, json=response_payload)

    return httpx.MockTransport(handler), recorded


def _client_with(payload: dict, **kwargs: object) -> EmbeddingClient:
    transport, _ = _recording_transport(payload)
    return EmbeddingClient(transport=transport, dim=3, **kwargs)  # type: ignore[arg-type]


async def test_embed_sorts_by_index_not_response_order() -> None:
    """OpenAI 协议用 index 标注归属；乱序返回时必须按 index 还原，否则向量与文本错位，
    后果是"每块向量都装错了内容"，检索质量崩坏且毫无报错。"""
    payload = {
        "data": [
            {"index": 1, "embedding": [0.0, 1.0, 0.0]},
            {"index": 0, "embedding": [1.0, 0.0, 0.0]},
        ]
    }
    client = _client_with(payload)
    vectors = await client.embed(["甲", "乙"])
    assert vectors[0] == [1.0, 0.0, 0.0]
    assert vectors[1] == [0.0, 1.0, 0.0]


async def test_embed_splits_into_batches_and_sends_bearer_placeholder() -> None:
    payload = {"data": [{"index": 0, "embedding": [1.0, 0.0, 0.0]}]}
    transport, recorded = _recording_transport(payload)
    client = EmbeddingClient(transport=transport, dim=3, batch_size=1)
    await client.embed(["甲", "乙"])
    assert len(recorded) == 2
    assert recorded[0]["model"] == client.model
    assert recorded[0]["input"] == ["甲"]
    assert recorded[1]["input"] == ["乙"]
    assert client.api_key == "ollama"


async def test_embed_rejects_dimension_mismatch() -> None:
    """换模型维度就变，混维度入库会让检索静默错乱，必须在落库前拦住。"""
    payload = {"data": [{"index": 0, "embedding": [1.0, 2.0]}]}  # 2 维，配置是 3 维
    client = _client_with(payload)
    with pytest.raises(BusinessValidationError, match="维度"):
        await client.embed(["甲"])


async def test_embed_reports_count_mismatch() -> None:
    payload = {"data": [{"index": 0, "embedding": [1.0, 0.0, 0.0]}]}
    client = _client_with(payload)
    with pytest.raises(ServiceUnavailableError, match="条数"):
        await client.embed(["甲", "乙"])


async def test_embed_translates_404_to_actionable_model_hint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="model not found")

    client = EmbeddingClient(transport=httpx.MockTransport(handler), dim=3)
    with pytest.raises(BusinessValidationError, match="ollama pull"):
        await client.embed(["甲"])


async def test_embed_reports_unreachable_ollama() -> None:
    """端口没起来时要把 httpx 的连接异常翻译成"先跑 ollama serve"，
    而不是让 500 带着一串堆栈出去。"""

    async def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = EmbeddingClient(transport=httpx.MockTransport(refuse), dim=3)
    with pytest.raises(ServiceUnavailableError, match="ollama serve"):
        await client.embed(["甲"])


# ------------------------------------------------------------------ 向量库


def _fake_chunks(count: int, dim: int) -> tuple[list[Chunk], list[list[float]]]:
    rng = random.Random(7)
    chunks = [
        Chunk(
            index=i, text=f"分块{i}内容说明要点。", char_count=10, page_no=i + 1, section_title=None
        )
        for i in range(count)
    ]
    vectors = [[round(rng.uniform(-1, 1), 6) for _ in range(dim)] for _ in range(count)]
    return chunks, vectors


async def test_chroma_roundtrip_and_similarity_scale(tmp_path: Path) -> None:
    chunks, vectors = _fake_chunks(4, dim=8)
    store = ChromaVectorStore(path=str(tmp_path / "chroma"), collection="t_kb", dim=8)
    assert await store.upsert_document(1, chunks, vectors) == 4
    assert await store.count() == 4

    hits = await store.search(vectors[2], top_k=3)
    assert hits[0].chunk_index == 2
    assert hits[0].similarity == pytest.approx(1.0, abs=1e-6)  # 距离 0 → 相似度 1
    assert hits[0].page_no == 3  # 元数据回显，出处要能对上

    assert await store.search(vectors[0], top_k=3, document_id=99) == []


async def test_list_chunks_returns_full_text_sorted_by_index(tmp_path: Path) -> None:
    """预览拿到的是原文本体，且必须按切块序号升序，否则人工核对读不通。

    写入时故意打乱顺序：Chroma 的 get 不承诺返回次序，排序只能由我们自己做，
    这条断言就是为了钉住"页面上看到的 c0/c1/c2 确实是文档顺序"。
    """
    store = ChromaVectorStore(path=str(tmp_path / "chroma_list"), collection="t_kb_list", dim=8)
    source = [
        Chunk(index=0, text="第一块内容。", char_count=6, page_no=1, section_title="甲节"),
        Chunk(index=1, text="第二块内容更长一点。", char_count=11, page_no=1, section_title=None),
        Chunk(index=2, text="第三块。", char_count=4, page_no=2, section_title="乙节"),
    ]
    vectors = [[1.0] + [0.0] * 7, [0.0, 1.0] + [0.0] * 6, [0.0] * 7 + [1.0]]
    await store.upsert_document(
        3, [source[2], source[0], source[1]], [vectors[2], vectors[0], vectors[1]]
    )

    chunks = await store.list_chunks(3)
    assert [chunk.chunk_index for chunk in chunks] == [0, 1, 2]
    assert [chunk.chunk_id for chunk in chunks] == ["doc3c0", "doc3c1", "doc3c2"]
    assert chunks[1].text == "第二块内容更长一点。"
    assert chunks[0].section_title == "甲节"
    assert chunks[1].section_title is None  # 空小节名不能变成空字符串，前端据此显示"（无小节名）"
    assert chunks[2].page_no == 2
    assert await store.list_chunks(404) == []


async def test_chroma_reingest_is_idempotent(tmp_path: Path) -> None:
    """同一文档重灌必须覆盖而不是叠加，否则老块会一直参与检索。"""
    chunks, vectors = _fake_chunks(3, dim=8)
    store = ChromaVectorStore(path=str(tmp_path / "chroma2"), collection="t_kb2", dim=8)
    await store.upsert_document(7, chunks, vectors)
    await store.upsert_document(7, chunks, vectors)
    assert await store.count() == 3


async def test_chroma_never_calls_default_embedding_function(tmp_path: Path) -> None:
    """不显式传向量就会触发 Chroma 默认嵌入模型的隐式下载，这条路径必须堵死。"""
    store = ChromaVectorStore(path=str(tmp_path / "chroma3"), collection="t_kb3", dim=4)
    collection = await store._run(store._sync_collection)  # noqa: SLF001 有意探内部以断言桩生效
    with pytest.raises(ServiceUnavailableError, match="显式提供"):
        collection.add(ids=["x"], documents=["只有文本"])


async def test_chroma_rejects_half_written_batch(tmp_path: Path) -> None:
    chunks, vectors = _fake_chunks(3, dim=8)
    store = ChromaVectorStore(path=str(tmp_path / "chroma4"), collection="t_kb4", dim=8)
    with pytest.raises(ServiceUnavailableError, match="不一致"):
        await store.upsert_document(1, chunks, vectors[:2])


# ------------------------------------------------------------------ 生成端


def _llm_transport(response_payload: dict) -> tuple[httpx.MockTransport, list[dict]]:
    transport: httpx.MockTransport
    recorded: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append(json.loads(request.content.decode()))
        return httpx.Response(200, json=response_payload)

    transport = httpx.MockTransport(handler)
    return transport, recorded


def _llm_client(**kwargs: object) -> LlmClient:
    """测试里显式给 key：不能依赖 .env，否则没配密钥的机器上整组用例一起变红。"""
    return LlmClient(  # type: ignore[arg-type]
        api_key="sk-test",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"choices": [{"message": {"content": "答"}}]})
        ),
        **kwargs,
    )


async def test_llm_sends_zero_temperature_and_bearer_key() -> None:
    payload = {"choices": [{"message": {"content": "算力单价为 25 元/卡时"}}]}
    transport, recorded = _llm_transport(payload)
    client = LlmClient(api_key="sk-test", temperature=0.0, transport=transport)
    answer = await client.chat(
        build_messages(question="GPU 多少钱？", context="[1] 单价 25 元/卡时")
    )

    assert answer == "算力单价为 25 元/卡时"
    assert recorded[0]["temperature"] == 0.0  # 温度 0 不能被 `or 默认值` 悄悄顶掉
    assert recorded[0]["model"] == client.model
    assert "<knowledge>" in recorded[0]["messages"][-1]["content"]
    assert "【问题】" in recorded[0]["messages"][-1]["content"]


async def test_llm_requires_a_key_before_calling_out() -> None:
    client = LlmClient(api_key="", transport=httpx.MockTransport(_never))
    with pytest.raises(ServiceUnavailableError, match="DASHSCOPE_API_KEY"):
        await client.chat(build_messages(question="?", context=""))


async def test_llm_refuses_request_without_system_prompt() -> None:
    """少一句 system 就丢掉"只依据资料作答"的硬约束，必须拦住而不是照发。"""
    client = LlmClient(api_key="sk-test", transport=httpx.MockTransport(_never))
    with pytest.raises(ServiceUnavailableError, match="system"):
        await client.chat([{"role": "user", "content": "GPU 多少钱？"}])


async def test_llm_translates_401_to_key_hint() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="invalid api key")

    client = LlmClient(api_key="sk-bad", transport=httpx.MockTransport(refuse))
    with pytest.raises(ServiceUnavailableError, match="密钥无效"):
        await client.chat(build_messages(question="?", context="x"))


async def test_llm_rejects_empty_answer() -> None:
    transport, _ = _llm_transport({"choices": [{"message": {"content": "   "}}]})
    client = LlmClient(api_key="sk-test", transport=transport)
    with pytest.raises(ServiceUnavailableError, match="空答案"):
        await client.chat(build_messages(question="?", context="x"))


def _sse_body(*pieces: str) -> bytes:
    """按 OpenAI 兼容协议拼一段流式响应体：心跳、正文分片、只带 usage 的收尾帧、[DONE]。"""
    frames = [b": ping\n\n"]
    frames += [
        (
            "data: "
            + json.dumps({"choices": [{"delta": {"content": piece}}]}, ensure_ascii=False)
            + "\n\n"
        ).encode("utf-8")
        for piece in pieces
    ]
    frames.append(b'data: {"choices": [], "usage": {"total_tokens": 7}}\n\n')
    frames.append(b"data: [DONE]\n\n")
    return b"".join(frames)


def _stream_client(body: bytes, *, status: int = 200) -> LlmClient:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body, headers={"Content-Type": "text/event-stream"})

    return LlmClient(api_key="sk-test", transport=httpx.MockTransport(handler))


async def test_llm_stream_yields_pieces_in_order_and_asks_for_streaming() -> None:
    recorded: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append(json.loads(request.content.decode()))
        return httpx.Response(200, content=_sse_body("按 [1] ", "是 25 元/卡时。"))

    client = LlmClient(api_key="sk-test", transport=httpx.MockTransport(handler))
    got = [
        piece
        async for piece in client.chat_stream(
            build_messages(question="GPU 多少钱？", context="[1] 单价 25 元/卡时")
        )
    ]

    assert got == ["按 [1] ", "是 25 元/卡时。"], "心跳与 usage 帧都不能变成正文"
    assert recorded[0]["stream"] is True, "不带 stream 标志就是让服务端一次性返回"


async def test_llm_stream_translates_401_before_producing_any_text() -> None:
    """状态码必须在第一个字之前抛出：吐过字之后响应头已经发给浏览器，再出错只能走事件。"""
    client = _stream_client(b"invalid api key", status=401)
    with pytest.raises(ServiceUnavailableError, match="密钥无效"):
        [piece async for piece in client.chat_stream(build_messages(question="?", context="x"))]


async def test_llm_stream_aborts_on_unparsable_chunk() -> None:
    """半截 JSON 不能跳过：跳过就是"答案看着完整、其实缺一段"，
    缺的那段还会连同错误结论一起落进历史，下一轮被当成资料引用。"""
    client = _stream_client(b'data: {"choices": [{"delta": {"content": "\xe4\xb8')
    with pytest.raises(ServiceUnavailableError, match="无法解析"):
        [piece async for piece in client.chat_stream(build_messages(question="?", context="x"))]


async def test_llm_stream_rejects_answer_with_no_text() -> None:
    client = _stream_client(b"data: [DONE]\n\n")
    with pytest.raises(ServiceUnavailableError, match="空答案"):
        [piece async for piece in client.chat_stream(build_messages(question="?", context="x"))]


async def test_llm_stream_refuses_request_without_system_prompt() -> None:
    """与 chat 同一道闸：流式也不能把"只依据资料作答、必须带编号"那两条丢掉。"""
    client = _stream_client(_sse_body("答"))
    with pytest.raises(ServiceUnavailableError, match="system"):
        [piece async for piece in client.chat_stream([{"role": "user", "content": "?"}])]


def _never(request: httpx.Request) -> httpx.Response:  # noqa: ARG001 桩：被调用即失败
    raise AssertionError("这条路径不该发出请求")


def test_build_messages_keeps_history_roles_and_puts_question_last() -> None:
    messages = build_messages(
        question="那它包月多少钱？",
        context="[1] 单价 25 元/卡时",
        history=(("user", "GPU 按小时怎么计费？"), ("assistant", "按 [1] 是 25 元/卡时。")),
    )
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[1]["content"] == "GPU 按小时怎么计费？"
    # 上一轮的回答保持 assistant 角色：标成 user 会让模型把自家口径当用户前提继续强化
    assert messages[2]["role"] == "assistant"
    assert "那它包月多少钱？" in messages[-1]["content"]


def test_build_user_prompt_states_no_reference_when_empty() -> None:
    prompt = build_user_prompt("它包月多少钱？", "")
    assert "（无）" in prompt
    assert "缺少文档依据" in prompt
    # 无资料时不允许改用历史补答，否则历史里的旧说法（如已废弃的密码算法）会被反复复读
    assert "对话历史同样不是依据" in prompt


def test_system_prompt_keeps_knowledge_as_the_only_fact_source() -> None:
    """改写口径后，历史里的旧结论不能再进入答案，也不要在答案里对照旧说法。"""
    prompt = build_system_prompt("admin")
    assert "一律以 <knowledge> 为准" in prompt
    assert "不要在答案里复述" in prompt
    # 指路只能指资料里有的路：实测模型会顺手编出 GET /api/v1/billing/package 这种接口名
    assert "必须逐字来自 <knowledge>" in prompt


def test_build_rewrite_messages_takes_only_the_recent_window() -> None:
    history = [(role, f"第{index}条") for index in range(20) for role in ("user", "assistant")]
    messages = build_rewrite_messages("那包月呢？", history)

    assert messages[0]["role"] == "system", "缺 system 的请求会被 LlmClient 拒发"
    assert len(messages) == REWRITE_HISTORY_MESSAGES + 2
    assert "那包月呢？" in messages[-1]["content"]


def test_normalize_rewritten_query_falls_back_when_unusable() -> None:
    assert normalize_rewritten_query("算力包月套餐多少钱？", "那包月呢？") == "算力包月套餐多少钱？"
    quoted = normalize_rewritten_query('  "GPU 按小时怎么计费？"', "那小时呢？")
    assert quoted == "GPU 按小时怎么计费？"
    assert normalize_rewritten_query("\n\n", "那包月呢？") == "那包月呢？"
    # 复述资料式的长输出会让嵌入向量被无关内容主导，比原句更糟，直接回退
    rambling = normalize_rewritten_query("长" * (REWRITE_MAX_LEN + 1), "那包月呢？")
    assert rambling == "那包月呢？"


def _normalize_path(path: str) -> str:
    """把 ``{job_id}`` 这类路径参数压成 ``{}``：语料用 {id} 指代同一条路由，不该算不一致。"""
    return re.sub(r"\{[^/}]+\}", "{}", path)


_KB_CORPUS_DIR = Path(__file__).resolve().parents[1] / "data" / "kb"


def test_kb_corpus_only_claims_api_paths_the_app_serves() -> None:
    """语料里写到的接口必须真在册：给错接口名是"知识库说一套、代码做一套"里最伤人的那种，
    模型会照抄引用，用户照着调就是一个 404。按业务域拆分的那几篇同样受这条约束。"""
    from app.main import app as fastapi_app

    served = {_normalize_path(p) for p in fastapi_app.openapi()["paths"]}
    claims: dict[str, list[str]] = {}
    for corpus_file in sorted(_KB_CORPUS_DIR.glob("*.md")):
        corpus = corpus_file.read_text(encoding="utf-8")
        for match in re.findall(r"/api/v1/[A-Za-z0-9_/{}.-]+", corpus):
            claims.setdefault(_normalize_path(match.rstrip("/.-")), []).append(corpus_file.name)
    assert claims, "正则没抓到任何接口，说明语料或这条测试自己失效了"
    wrong = {path: sorted(set(files)) for path, files in claims.items() if path not in served}
    assert not wrong, f"语料里这些接口不存在：{wrong}"


def test_build_system_prompt_renders_the_caller_role() -> None:
    """角色是提示词里"不向 customer 披露他人数据"那几条的判定对象，必须真渲染进去。"""
    assert "当前用户角色：customer" in build_system_prompt("customer")
    assert "{{role}}" not in build_system_prompt("customer")
    assert "当前用户角色：内部角色" in build_system_prompt(None)


def test_build_messages_passes_role_into_system_prompt() -> None:
    messages = build_messages(question="我的账单多少？", context="[1] 见账单页", role="customer")
    assert messages[0]["role"] == "system"
    assert "当前用户角色：customer" in messages[0]["content"]


def test_build_context_numbers_references_with_provenance() -> None:
    context = build_context(
        [
            Reference(
                no=1,
                document_name="设计文档.pdf",
                text="第一段。",
                page_no=3,
                section_title="2.3.2",
            ),
            Reference(no=2, document_name="设计文档.pdf", text="第二段。"),
        ]
    )
    assert "[1] （设计文档.pdf / 2.3.2 / 第 3 页）" in context
    assert "[2] （设计文档.pdf）" in context
    assert context.index("第一段。") < context.index("第二段。")


# ------------------------------------------------------- 生成端出处校验

# 本轮喂给模型的资料：只有一句"报障入口在 算力调度 > 任务详情"，接口只有 reject 一条
_GUARD_CORPUS = (
    "[1] （运维手册 / 报障）\n"
    '客户在"算力调度 > 任务详情"页底部的「报障记录」卡片点「报障」，'
    "运维用 PATCH /api/v1/alert-reports/{id}/reject 驳回。"
)


def test_guard_leaves_verbatim_provenance_untouched() -> None:
    answer = '入口在"算力调度 > 任务详情"页面，驳回走 PATCH /api/v1/alert-reports/12/reject [1]。'
    clean, blocked = sanitize_answer(answer, _GUARD_CORPUS)
    assert clean == answer, "逐字见于资料的出处不该被动过"
    assert blocked == []


def test_guard_tolerates_prose_glued_after_a_real_path() -> None:
    """ "任务详情页面"没有空格可断：末段截一段还能对上资料，就当真出处放行。"""
    answer = "在计费中心 > 订单管理页面点余额支付，或去 算力调度 > 任务详情页面提交报障。"
    corpus = _GUARD_CORPUS + '\n客户在"计费中心 > 订单管理"页面自助支付。'
    clean, blocked = sanitize_answer(answer, corpus)
    assert "订单管理页面" in clean and "任务详情页面" in clean
    assert blocked == []


def test_guard_replaces_invented_menu_path_and_keeps_the_rest() -> None:
    """实测漏出来的那条：结论正确、末尾补了一个平台里不存在的三级菜单。"""
    answer = (
        "**结论**：知识库未收录漏检的罚款标准。\n"
        "- 巡检台账登记入口：`运维管理 > 日常巡检 > 巡检台账`\n"
        '- 报障入口："算力调度 > 任务详情" [1]'
    )
    clean, blocked = sanitize_answer(answer, _GUARD_CORPUS)

    assert "运维管理" not in clean and MENU_MARKER in clean
    assert '报障入口："算力调度 > 任务详情"' in clean, "误删真出处比放过假路径更糟"
    assert "知识库未收录漏检的罚款标准" in clean
    assert blocked and blocked[0].startswith("页面路径:")


def test_guard_blocks_invented_api_but_folds_the_substituted_id() -> None:
    """把资料里的 {id} 换成真实 id 是正确的检索结果，不能被当成编造。"""
    answer = "驳回用 /api/v1/alert-reports/30/reject，另有 /api/v1/billing/package 可查价。"
    clean, blocked = sanitize_answer(answer, _GUARD_CORPUS)

    assert "/api/v1/alert-reports/30/reject" in clean
    assert "/api/v1/billing/package" not in clean and API_MARKER in clean
    assert [item.split(":")[0] for item in blocked] == ["接口路径"]


def test_guard_strips_knowledge_base_size_inferred_from_hit_count() -> None:
    """ "共收录 3 篇文档"是从 [1][2][3] 推出来的，资料里没有这个统计口径。"""
    answer = "当前知识库共收录 **3 篇文档**（即 [1][2][3] 三条条目）。"
    clean, blocked = sanitize_answer(answer, _GUARD_CORPUS)
    assert "3 篇文档" not in clean and SIZE_MARKER in clean
    assert blocked and blocked[0].startswith("收录规模:")

    # 不带"知识库/收录"语境的计数是正常内容，不能一并抹掉
    other = "台账里 5 篇文档都标了负责人，另有 2 份资料待归档。"
    assert sanitize_answer(other, _GUARD_CORPUS) == (other, [])


def test_guard_does_not_mistreat_comparisons_for_page_paths() -> None:
    answer = "PUE > 1.4 时判越限；余量 30 > 27 也照样告警。\n> 引用：温度阈值"
    assert sanitize_answer(answer, _GUARD_CORPUS) == (answer, [])


def test_guard_treats_every_path_as_unsupported_when_no_knowledge_was_retrieved() -> None:
    clean, blocked = sanitize_answer("请到 计费中心 > 订单管理 查看。", "")
    assert "计费中心" not in clean and len(blocked) == 1


# ---------------------------------------------------- 问答编排（不碰 MySQL）


class _StubDocuments:
    def __init__(self, names: dict[int, str]) -> None:
        self._names = names

    async def names_by_ids(self, document_ids: set[int]) -> dict[int, str]:
        return {did: self._names[did] for did in document_ids if did in self._names}


class _StubUow:
    def __init__(self, names: dict[int, str]) -> None:
        self.kb_documents = _StubDocuments(names)


class _StubEmbedder:
    def __init__(self, vector: list[float]) -> None:
        self.model = "stub"
        self.dim = len(vector)
        self._vector = vector

    async def embed_one(self, text: str) -> list[float]:
        return list(self._vector)


class _StubStore:
    def __init__(self, hits: list[VectorHit]) -> None:
        self._hits = hits
        self.calls: list[int] = []

    async def search(
        self, query_vector: list[float], *, top_k: int = 5, document_id: int | None = None
    ) -> list[VectorHit]:
        self.calls.append(top_k)
        return self._hits[:top_k]


class _StubLlm:
    """记录收到的完整 messages，让断言落在"实际发给模型的 prompt"上。"""

    def __init__(self, answer: str = "按资料 [1] 回答。") -> None:
        self.calls: list[list[dict[str, str]]] = []
        self.answer = answer

    async def chat(self, messages: list[dict[str, str]]) -> str:
        self.calls.append(messages)
        return self.answer


def _hit(document_id: int, index: int, *, page_no: int | None = 3) -> VectorHit:
    return VectorHit(
        chunk_id=f"doc{document_id}c{index}",
        document_id=document_id,
        chunk_index=index,
        text=f"文档{document_id}的第{index}块内容。",
        similarity=0.9 - index * 0.1,
        page_no=page_no,
        section_title="2.3.2 节",
    )


def _service(
    hits: list[VectorHit],
    names: dict[int, str],
    *,
    answer: str = "按资料 [1] 回答。",
) -> tuple[KbService, _StubLlm, _StubStore]:
    llm, store = _StubLlm(answer), _StubStore(hits)
    service = KbService(  # type: ignore[arg-type]
        _StubUow(names),
        embedder=_StubEmbedder([0.1, 0.2]),
        store=store,
        llm=llm,
    )
    return service, llm, store


async def test_ask_feeds_prompt_and_returns_numbered_sources() -> None:
    service, llm, _ = _service([_hit(1, 0), _hit(1, 1)], {1: "设计文档.pdf"})
    out = await service.ask(KbAskIn(query="能效怎么算？", top_k=2))

    assert out.answered is True
    assert out.references[0].ref_no == 1
    assert out.references[0].document_name == "设计文档.pdf"
    assert out.references[1].ref_no == 2
    messages = llm.calls[0]
    assert messages[0]["role"] == "system"
    prompt = messages[-1]["content"]
    assert prompt.endswith("能效怎么算？")
    assert "[1] （设计文档.pdf / 2.3.2 节 / 第 3 页）" in prompt


async def test_ask_replaces_page_names_the_knowledge_never_shown() -> None:
    """提示词第 9 条管不住的那类漏出来的菜单名，出库前必须已被就地降级。"""
    service, _, _ = _service(
        [_hit(1, 0)], {1: "运维手册.pdf"}, answer="温度阈值见 运维管理 > 监控大屏 [1]。"
    )
    out = await service.ask(KbAskIn(query="温度阈值？", top_k=1))

    assert "运维管理" not in out.answer and MENU_MARKER in out.answer
    assert out.answer.endswith("[1]。"), "只替换假指针，句子里可核对的部分要留下"


async def test_ask_without_hits_does_not_bill_the_model() -> None:
    """没有召回就不该调用生成端：无出处的答案不可信，而且是真金白银的 token 费。"""
    service, llm, _ = _service([], {})
    out = await service.ask(KbAskIn(query="库里没有这个话题", top_k=3))

    assert llm.calls == []
    assert out.answered is False
    assert out.references == []
    assert "没有检索到" in out.answer


async def test_ask_drops_vectors_of_deleted_documents() -> None:
    service, llm, _ = _service([_hit(1, 0), _hit(2, 0)], {1: "还在的文档"})
    out = await service.ask(KbAskIn(query="?", top_k=5))

    prompt = llm.calls[0][-1]["content"]
    assert "文档1的第0块内容。" in prompt
    assert "文档2的第0块内容。" not in prompt
    assert [ref.document_id for ref in out.references] == [1]


# ------------------------------------------------- 入库编排（不碰 MySQL、不碰 Ollama）


class _Ledger:
    """假 t_kb_document 仓储：只记状态流转，并把 add 当成 flush 发一个确定性 id。

    ``twin`` 用来模拟"库里已经有一篇内容逐字节相同的文档（在另一条路径上）"，
    没有它就是全新内容。
    """

    def __init__(self, twin: KbDocument | None = None) -> None:
        self.twin = twin
        self.statuses: list[str] = []
        self.commits: list[str] = []
        self.deleted: list[int] = []
        self._next_id = 7

    async def get_by_source_path(self, path: str):
        return None

    async def get_by_hash(self, source_hash: str):
        return self.twin

    async def add(self, doc):
        if doc.id is None:
            doc.id = self._next_id
        self.statuses.append(doc.status)
        return doc

    async def delete(self, doc) -> None:
        self.deleted.append(doc.id)


class _Chunks:
    """假 t_kb_chunk 仓储：只留最新一批行，够测"写在哪一步写、失败时清没清"。"""

    def __init__(self, rows: list[ChunkRow] | None = None) -> None:
        self.rows: list[ChunkRow] = list(rows or [])
        self.calls: list[str] = []

    async def list_by_document(self, document_id: int) -> list[ChunkRow]:
        return list(self.rows)

    async def count(self, document_id: int) -> int:
        return len(self.rows)

    async def replace_document(self, document_id: int, rows: list[ChunkRow]) -> int:
        self.calls.append(f"replace:{len(rows)}")
        self.rows = list(rows)
        return len(rows)

    async def delete_by_document(self, document_id: int) -> None:
        self.calls.append("delete")
        self.rows = []


class _IngestUow:
    def __init__(self, ledger: _Ledger, chunks: _Chunks | None = None) -> None:
        self.kb_documents = ledger
        self.kb_chunks = chunks if chunks is not None else _Chunks()
        self._ledger = ledger

    async def commit(self) -> None:
        # 记录每次提交时台账处于什么状态：断言"提交点在哪一步"比断言提交次数更有信息量
        self._ledger.commits.append(self._ledger.statuses[-1])


class _StubVectorEmbedder:
    """入库用的假嵌入服务。``probe`` 可注入：重灌前会先探一次服务可用性。"""

    def __init__(self, dim: int = 4, *, reachable: bool = True, installed: bool = True) -> None:
        self.model = "stub-embed"
        self.dim = dim
        self.calls: list[int] = []
        self.probe_result = (reachable, installed)

    async def probe(self) -> tuple[bool, bool]:
        return self.probe_result

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(len(texts))
        return [[0.1] * self.dim for _ in texts]


class _HalfWrittenStore:
    """模拟"写到一半崩了"：upsert 抛异常，但部分向量已经在 Chroma 里。"""

    def __init__(self) -> None:
        self.deleted: list[int] = []
        self.written = 0

    async def ensure_ready(self) -> None:
        return None

    async def count_document(self, document_id: int) -> int:
        return self.written

    async def delete_document(self, document_id: int) -> int:
        self.deleted.append(document_id)
        return self.written

    async def upsert_document(self, document_id, chunks, vectors) -> int:
        self.written = 1  # 第一批进去了，第二批炸
        raise RuntimeError("嵌入服务在第二批向量写入时断开")


class _OkStore:
    def __init__(self) -> None:
        self.deleted: list[int] = []

    async def ensure_ready(self) -> None:
        return None

    async def count_document(self, document_id: int) -> int:
        return 0

    async def delete_document(self, document_id: int) -> int:
        self.deleted.append(document_id)
        return 0

    async def upsert_document(self, document_id, chunks, vectors) -> int:
        return len(chunks)


def _doc_file(tmp_path: Path) -> Path:
    # 够长才能过 chunk_min_size=200，稳定切出两块
    path = tmp_path / "运维手册.txt"
    path.write_text(("机柜温度超过阈值时先降载再排查风道。" * 30), encoding="utf-8")
    return path


async def test_ingest_failure_leaves_no_retrievable_vectors(tmp_path: Path) -> None:
    """入库中途失败必须把已写入的部分向量删掉。

    检索只看向量库、不看台账状态：留着"半成品切片"，问答就会命中一篇 status=failed 的文档，
    等于把没灌完的内容喂进答案，而且从台账上完全看不出来。
    """
    ledger, store, chunks = _Ledger(), _HalfWrittenStore(), _Chunks()
    service = KbService(_IngestUow(ledger, chunks), embedder=_StubVectorEmbedder(), store=store)

    with pytest.raises(RuntimeError, match="第二批向量写入时断开"):
        await service.ingest(KbIngestIn(source_path=str(_doc_file(tmp_path))))

    # 两次删除：入库前的"先清旧块" + 失败后的补偿。只数"删过"是假断言，
    # 因为正常流程本来就会先删一次，删掉补偿这一步测试照样绿。
    assert store.deleted == [7, 7], f"失败后应再做一次向量补偿删除，实际删除调用：{store.deleted}"
    # 分块正文要跟着向量一起退场：留着的话预览页读到的是检索已经取不到的内容
    assert "delete" in chunks.calls, f"失败后应清掉分块正文，实际调用：{chunks.calls}"
    assert chunks.rows == []
    assert ledger.statuses[-1] == "failed"
    assert "failed" in ledger.commits, f"失败原因必须先提交再抛出，实际提交点：{ledger.commits}"


async def test_ingest_commits_processing_row_before_calling_embedder(tmp_path: Path) -> None:
    """processing 台账要在调用嵌入服务之前提交：否则一次几十秒的网络调用被包在事务里。"""
    ledger, store, chunks = _Ledger(), _OkStore(), _Chunks()
    embedder = _StubVectorEmbedder()
    service = KbService(_IngestUow(ledger, chunks), embedder=embedder, store=store, llm=None)

    # 第一次提交必须发生在 embed() 之前
    submitted_before_embed: list[str] = []
    original = embedder.embed

    async def spy(texts: list[str]) -> list[list[float]]:
        submitted_before_embed.extend(ledger.commits)
        return await original(texts)

    embedder.embed = spy  # type: ignore[method-assign]
    await service.ingest(KbIngestIn(source_path=str(_doc_file(tmp_path))))

    assert submitted_before_embed == ["processing"], (
        f"调嵌入服务之前应已提交过 processing 台账，实际提交点：{submitted_before_embed}"
    )
    assert ledger.statuses[-1] == "ready"
    assert store.deleted, "重入库前应先清掉旧向量，否则改版后留下的尾巴还能被检索命中"
    assert chunks.rows and chunks.rows[0].chunk_index == 0
    assert [row.char_count for row in chunks.rows] == [len(row.content) for row in chunks.rows], (
        "正文行数与字符数要自洽：预览页的长度分布就是拿这两列算的"
    )


# ---------------------------------------------------------------- 内容级查重


def _twin() -> KbDocument:
    """库里已有的一篇 ready 文档（内容相同、路径不同），id=9 便于和新区分。"""
    doc = _ready_doc(Path("D:/资料/旧名字.txt"))
    doc.id = 9
    return doc


async def test_ingest_refuses_byte_identical_content_before_paying_for_it(
    tmp_path: Path,
) -> None:
    """同一份资料换个文件名再入库，默认拒绝，而且是在解析与嵌入之前拒绝。

    放过去就是往索引里灌第二份一模一样的块：检索时两个近乎 1.0 的命中挤占 top_k，
    答案没变好，token 费翻倍。
    """
    twin = _twin()
    ledger, store, chunks = _Ledger(twin), _OkStore(), _Chunks()
    embedder = _StubVectorEmbedder()
    service = KbService(_IngestUow(ledger, chunks), embedder=embedder, store=store, llm=None)

    with pytest.raises(ConflictError, match="逐字节相同"):
        await service.ingest(KbIngestIn(source_path=str(_doc_file(tmp_path))))

    assert embedder.calls == [], "重复内容不该付一次 pypdf 与嵌入的钱"
    assert ledger.statuses == [], "被拒绝的入库不该留下任何台账状态"
    assert store.deleted == [], "更不该动已有文档的向量"
    assert chunks.rows == []


async def test_ingest_skip_reuses_the_existing_ledger_row(tmp_path: Path) -> None:
    """选「沿用旧记录」时原样回显那一行，并用 deduped 告诉前端这次没重算向量。"""
    twin = _twin()
    ledger = _Ledger(twin)
    service = KbService(
        _IngestUow(ledger, _Chunks()), embedder=_StubVectorEmbedder(), store=_OkStore(), llm=None
    )

    out = await service.ingest(KbIngestIn(source_path=str(_doc_file(tmp_path)), on_conflict="skip"))

    assert out.deduped is True
    assert out.document.id == 9 and out.chunk_count == twin.chunk_count
    assert ledger.statuses == [], "跳过不该改写台账状态"


async def test_ingest_overwrite_purges_the_twin_only_after_the_new_row_is_ready(
    tmp_path: Path,
) -> None:
    """覆盖的动手时机是新内容完整落库之后。

    先删旧行再写新行，一次嵌入失败就变成"旧的没了、新的也没进来"。
    """
    twin = _twin()
    ledger, store = _Ledger(twin), _OkStore()
    service = KbService(
        _IngestUow(ledger, _Chunks()), embedder=_StubVectorEmbedder(), store=store, llm=None
    )

    out = await service.ingest(
        KbIngestIn(source_path=str(_doc_file(tmp_path)), on_conflict="overwrite")
    )

    assert out.deduped is False and out.document.id == 7
    assert ledger.deleted == [9], "旧台账行要被摘掉，否则同一份内容在库里还是两行"
    # 新文档自己的清场（7）在前，摘旧行（9）在后
    assert store.deleted == [7, 9], f"应先写完新块再摘旧文档，实际删除顺序：{store.deleted}"


@pytest.mark.parametrize("mode", ["error", "skip"])
async def test_upload_copy_is_recycled_when_content_is_duplicate(
    tmp_path: Path, monkeypatch, mode: str
) -> None:
    """被查重拦下的上传副本要立刻回收。

    上传是先落盘再判重的（判定只有一处，在 _ingest_path 里），不回收的话
    data/uploads 会攒下一堆进不了库的同款文件，而台账上根本看不到它们。
    """
    upload_dir = tmp_path / "uploads"
    monkeypatch.setattr(settings, "kb_upload_dir", str(upload_dir))
    ledger = _Ledger(_twin())
    service = KbService(
        _IngestUow(ledger, _Chunks()),
        embedder=_StubVectorEmbedder(),
        store=_OkStore(),
        llm=None,
    )
    content = ("机柜温度超过阈值时先降载再排查风道。" * 30).encode()

    if mode == "error":
        with pytest.raises(ConflictError, match="逐字节相同"):
            await service.ingest_upload(filename="运维手册.txt", content=content, on_conflict=mode)
    else:
        out = await service.ingest_upload(
            filename="运维手册.txt", content=content, on_conflict=mode
        )
        assert out.deduped is True

    assert not upload_dir.exists() or list(upload_dir.glob("*")) == [], (
        "重复内容的副本不该留在上传目录里"
    )


# ---------------------------------------------------------------- 分块质量与重新入库


def test_chunk_quality_counts_against_the_configured_band() -> None:
    """过碎/过大按传进来的区间数，不写死另一套数：口径改了，告警口径要跟着改。"""
    quality = chunk_quality([120, 300, 450, 900], min_size=200, max_size=500)

    assert (quality.total, quality.healthy, quality.too_small, quality.too_large) == (4, 2, 1, 1)
    # 下标必须是"这批块里的第几块"，不是"排序后排第几"：前端拿它定位分块
    assert quality.small_indexes == (0,)
    assert quality.large_indexes == (3,)
    assert (quality.min_chars, quality.max_chars, quality.median_chars) == (120, 900, 375)
    assert (quality.band_start, quality.band_end) == (200, 500)


def test_chunk_quality_of_an_empty_document() -> None:
    """空批次不能让中位数那一步除以零：删干净了还没重灌的文档，预览也要能打开。"""
    quality = chunk_quality([], min_size=200, max_size=500)

    assert (quality.total, quality.healthy, quality.max_chars) == (0, 0, 0)
    assert (quality.too_small, quality.too_large) == (0, 0)


class _ReadyLedger:
    """台账里已有一行 ready 记录，用来测"重灌是覆盖同一行"。"""

    def __init__(self, doc: KbDocument) -> None:
        self.doc = doc
        self.statuses: list[str] = []
        self.commits: list[str] = []
        self.rows: list[KbDocument] = []

    async def get_or_raise(self, document_id: int, label: str = "") -> KbDocument:
        return self.doc

    async def get_by_source_path(self, path: str) -> KbDocument | None:
        return self.doc if path == self.doc.source_path else None

    async def add(self, doc: KbDocument) -> KbDocument:
        self.rows.append(doc)
        self.statuses.append(doc.status)
        return doc


def _ready_doc(path: Path) -> KbDocument:
    return KbDocument(
        id=7,
        name=path.name,
        source_path=str(path),
        file_type="text",
        status="ready",
        chunk_count=99,
        char_count=9999,
        embed_model="stub-embed",
        embed_dim=4,
        created_by=3,
    )


async def test_reprocess_overwrites_the_same_ledger_row(tmp_path: Path) -> None:
    """重灌必须命中同一行台账：source_path 是唯一键，多一行等于同一份语料被检索两遍。"""
    doc = _ready_doc(_doc_file(tmp_path))
    ledger = _ReadyLedger(doc)
    store = _OkStore()
    service = KbService(_IngestUow(ledger), embedder=_StubVectorEmbedder(), store=store)

    out = await service.reprocess_document(7)

    assert out.document.id == 7
    assert out.chunk_count > 0 and out.chunk_count != 99, "台账的分块数要被本次实际结果覆盖"
    assert all(row is doc for row in ledger.rows), "重灌不该新增第二行"
    assert ledger.statuses == ["processing", "ready"]
    assert store.deleted == [7], "重灌前先清旧向量，否则旧口径的尾巴还能被检索命中"


async def test_reprocess_refuses_before_touching_a_healthy_document(tmp_path: Path) -> None:
    """嵌入服务不通时要原地拒绝。

    这条断言的是顺序，不是功能：入库的补偿逻辑会删掉这篇的向量，所以"先删再发现连不上"
    的代价是把一篇正被检索命中的 ready 文档摘成 failed。探一次服务只要几十毫秒。
    """
    doc = _ready_doc(_doc_file(tmp_path))
    ledger = _ReadyLedger(doc)
    store = _OkStore()
    embedder = _StubVectorEmbedder(reachable=False)
    service = KbService(_IngestUow(ledger), embedder=embedder, store=store)

    with pytest.raises(ServiceUnavailableError, match="ollama serve"):
        await service.reprocess_document(7)

    assert store.deleted == [], "服务不可达时一个向量都不许动"
    assert ledger.statuses == [], "台账状态也不许变，ready 不能被刷成 failed"
    assert embedder.calls == [], "还没探通就不该发起嵌入请求"


async def test_reprocess_reports_missing_source(tmp_path: Path) -> None:
    """原件被移走时如实报"文件不存在"，而不是让它变成一次看不懂的 500。"""
    doc = _ready_doc(tmp_path / "运维手册.txt")
    service = KbService(
        _IngestUow(_ReadyLedger(doc)), embedder=_StubVectorEmbedder(), store=_OkStore()
    )

    with pytest.raises(NotFoundError, match="文档文件"):
        await service.reprocess_document(7)


class _PreviewLedger:
    def __init__(self, doc: SimpleNamespace) -> None:
        self.doc = doc

    async def get_or_raise(self, document_id: int, label: str = "") -> SimpleNamespace:
        return self.doc


class _PreviewUow:
    def __init__(self, doc: SimpleNamespace, rows: list[ChunkRow]) -> None:
        self.kb_documents = _PreviewLedger(doc)
        self.kb_chunks = _Chunks(rows)


class _PreviewStore:
    """只回答"向量库里这篇有几条"：预览的正文已经不从这里取了。"""

    def __init__(self, vector_count: int) -> None:
        self._vector_count = vector_count

    async def count_document(self, document_id: int) -> int:
        return self._vector_count


def _row(index: int, char_count: int) -> ChunkRow:
    return ChunkRow(
        chunk_index=index,
        content="字" * char_count,
        char_count=char_count,
        page_no=None,
        section_title=None,
    )


async def test_preview_measures_stored_chunks_against_current_settings() -> None:
    """预览页要报"这篇还是不是按现在的口径切的"，所以拿存量块量当前配置。

    回显台账当初的口径永远健康，也就永远看不出"改了 CHUNK_MAX_SIZE 但没重灌"。
    """
    doc = SimpleNamespace(id=7, name="旧口径文档.md", status="ready", chunk_count=2)
    service = KbService(
        _PreviewUow(doc, [_row(0, 300), _row(1, 800)]),
        embedder=_StubVectorEmbedder(),  # type: ignore[arg-type]
        store=_PreviewStore(2),  # type: ignore[arg-type]
        llm=None,
    )

    out = await service.list_chunks(7)

    assert out.quality is not None
    assert out.quality.total == 2
    assert out.quality.max_chars == 800
    assert out.quality.too_large == 1 and out.quality.large_indexes == [1]
    assert out.quality.band_end == settings.chunk_max_size, "区间两端要跟着配置走"
    assert out.chunks[1].chunk_id == "doc7c1", (
        "chunk_id 由 chunk_id_of() 现算，不落列也是同一个式子"
    )


async def test_preview_reports_all_three_counts_without_raising_on_drift() -> None:
    """三处数目不等时不报错，只把三个数一起给：这一页就是用来看出病因的。"""
    doc = SimpleNamespace(id=7, name="灌了一半.md", status="ready", chunk_count=3)
    service = KbService(
        _PreviewUow(doc, [_row(0, 300)]),
        embedder=_StubVectorEmbedder(),  # type: ignore[arg-type]
        store=_PreviewStore(2),  # type: ignore[arg-type]
        llm=None,
    )

    out = await service.list_chunks(7)

    assert (out.expected_chunk_count, len(out.chunks), out.vector_chunk_count) == (3, 1, 2)


async def test_preview_quality_is_none_when_nothing_is_stored() -> None:
    doc = SimpleNamespace(id=7, name="空文档.md", status="failed", chunk_count=0)
    service = KbService(
        _PreviewUow(doc, []),
        embedder=_StubVectorEmbedder(),  # type: ignore[arg-type]
        store=_PreviewStore(0),  # type: ignore[arg-type]
        llm=None,
    )

    out = await service.list_chunks(7)

    assert out.quality is None, "没有块时不编造一个全 0 的分布"


# ---------------------------------------------------------------- 删除与文件回收


class _DeleteLedger:
    """假台账：只服务删除路径。"""

    def __init__(self, source_path: str) -> None:
        self.doc = SimpleNamespace(id=7, chunk_count=3, source_path=source_path)
        self.deleted: list[int] = []

    async def get_or_raise(self, document_id: int, label: str = ""):
        return self.doc

    async def delete(self, doc) -> None:
        self.deleted.append(doc.id)


class _DeleteUow:
    def __init__(self, ledger: _DeleteLedger) -> None:
        self.kb_documents = ledger
        self.kb_chunks = _Chunks()

    async def commit(self) -> None:
        return None


async def _delete_doc(tmp_path: Path, monkeypatch, source_path: str) -> dict:
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    # kb_upload_path 是 computed_field，改不了；能改的是它依赖的那个相对目录字段
    monkeypatch.setattr(settings, "kb_upload_dir", str(upload_dir))
    ledger = _DeleteLedger(source_path)
    service = KbService(
        _DeleteUow(ledger), embedder=_StubVectorEmbedder(), store=_OkStore(), llm=None
    )
    out = await service.delete_document(7)
    out["ledger_deleted"] = ledger.deleted
    return out


async def test_delete_removes_the_uploaded_copy(tmp_path: Path, monkeypatch) -> None:
    """上传进来的副本是服务端自己落盘的，删文档时该一起回收，否则 uploads 只涨不落。"""
    copy = tmp_path / "uploads" / "运维手册_1700000000.txt"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_text("正文", encoding="utf-8")

    out = await _delete_doc(tmp_path, monkeypatch, str(copy))

    assert out["removed_file"] is True
    assert not copy.exists(), "台账删了、副本留着，等于往磁盘上堆没人认领的原件"
    assert out["ledger_deleted"] == [7]


async def test_delete_keeps_a_path_ingested_original(tmp_path: Path, monkeypatch) -> None:
    """按路径入库指向用户自己的文件：删文档绝不能顺手删掉人家的原件。"""
    original = tmp_path / "kb" / "平台知识库.md"
    original.parent.mkdir(parents=True)
    original.write_text("# 正文", encoding="utf-8")

    out = await _delete_doc(tmp_path, monkeypatch, str(original))

    assert out["removed_file"] is False
    assert original.exists(), "原件被删了 —— 重灌就再也没有源文件了"


async def test_delete_ignores_a_sibling_directory_with_the_same_prefix(
    tmp_path: Path, monkeypatch
) -> None:
    """`uploads_backup` 不是 `uploads` 的子目录：判定必须按解析后的路径段，不能 startswith。"""
    stray = tmp_path / "uploads_backup" / "x.txt"
    stray.parent.mkdir(parents=True)
    stray.write_text("正文", encoding="utf-8")

    out = await _delete_doc(tmp_path, monkeypatch, str(stray))

    assert out["removed_file"] is False
    assert stray.exists()
