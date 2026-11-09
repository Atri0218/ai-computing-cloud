"""知识库接口 Schema：文档台账、入库、语义检索、状态。"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal, get_args

from pydantic import Field, field_validator, model_validator

from app.core.config import settings
from app.schemas.common import AppBaseModel, ORMModel

# 台账状态机：pending -> processing -> ready，任一步异常 -> failed
# 用 Literal 而不是裸 str，筛列表时传错状态能当场 422，而不是静默返回空集
KbDocStatus = Literal["pending", "processing", "ready", "failed"]
KB_DOC_STATUSES: tuple[str, ...] = get_args(KbDocStatus)

# 内容级重复（sha256 撞上另一条路径的台账）时的三种处置。
# 默认 error 而不是 overwrite：查重拦的就是"同一份资料被灌了两遍"，
# 静默覆盖会让刚传上去的那篇替掉库里另一篇，而用户可能只是手滑传了同一个文件。
KbConflictMode = Literal["error", "skip", "overwrite"]
KB_CONFLICT_MODES: tuple[str, ...] = get_args(KbConflictMode)

# 评估题型：uncovered 不进命中率的分母，它考的是"库里没有的时候有没有老实说没有"。
# 前端 frontend/src/api/index.js 的 KB_EVAL_KINDS 是同一份取值的镜像，改这里要一起改。
KbEvalKind = Literal["direct", "paraphrase", "uncovered"]
KB_EVAL_KINDS: tuple[str, ...] = get_args(KbEvalKind)
KbEvalExpectMode = Literal["any", "all"]
# 题号唯一且建好后不可改：报表与对比都拿它指代一道题，改号等于换了一道题的历史
_CASE_NO_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,15}$")
_KEYWORD_MAX_LENGTH = 64


class KbDocumentOut(ORMModel):
    """台账出参。不返回分块正文——那属于向量库，列表页只需要统计量。"""

    id: int
    name: str
    source_path: str
    file_type: str
    status: str
    chunk_count: int
    char_count: int
    embed_model: str
    embed_dim: int
    error_message: str | None = None
    created_by: int | None = None


class KbChunkOut(AppBaseModel):
    """一个已入库分块。出处三元组（页码/小节/序号）决定它能不能被人工回溯。"""

    chunk_id: str
    chunk_index: int
    text: str
    char_count: int
    page_no: int | None = None
    section_title: str | None = None


class KbChunkQualityOut(AppBaseModel):
    """分块长度分布。区间两端回显的是**当前配置**，不是文档里的固定数。

    ``too_large`` 不为零说明这篇还是按旧口径灌的——新切的块已被 ``_hard_split``
    夹在上限内，所以这一项就是"该重新入库了"的信号；``too_small`` 只作说明，
    一句话小节的原文本来就短，不该被当成故障。
    """

    total: int
    band_start: int = Field(description="当前 chunk_min_size")
    band_end: int = Field(description="当前 chunk_max_size")
    min_chars: int
    max_chars: int
    avg_chars: int
    median_chars: int
    healthy: int
    too_small: int
    too_large: int
    small_indexes: list[int] = Field(default_factory=list, description="过碎的分块序号")
    large_indexes: list[int] = Field(default_factory=list, description="过大的分块序号")


class KbChunksOut(AppBaseModel):
    document_id: int
    document_name: str
    status: str = Field(
        description="台账状态：processing/failed 时读到的是上一次入库留下的正文，本轮结果还没提交"
    )
    expected_chunk_count: int = Field(
        description="台账记的分块数；与正文行数或向量条数不等说明三处漂移"
    )
    vector_chunk_count: int = Field(
        description="这篇在向量库里的条数。检索只认它，所以它和正文行数不等时以它为准"
    )
    chunks: list[KbChunkOut] = Field(default_factory=list)
    quality: KbChunkQualityOut | None = Field(
        default=None, description="长度分布与越界计数；库里没有分块时为 None"
    )


class KbIngestIn(AppBaseModel):
    """按服务器本地路径入库。

    路径不做任意拼接：这是"读服务器上已存在的文件"的能力，
    能上传的目录由 /kb/documents/upload 单独负责，避免把接口变成任意文件读取入口。
    """

    source_path: str = Field(min_length=1, max_length=512, description="源文件绝对路径")
    name: str | None = Field(default=None, max_length=255, description="展示名，缺省取文件名")
    on_conflict: KbConflictMode = Field(
        default="error",
        description="内容与库里另一篇逐字节相同时的处置："
        "error 拒绝 / skip 沿用旧记录 / overwrite 覆盖旧记录",
    )


class KbSearchIn(AppBaseModel):
    query: str = Field(min_length=1, max_length=2000, description="自然语言问题")
    top_k: int = Field(
        default=settings.kb_top_k, ge=1, le=settings.kb_max_top_k, description="返回条数"
    )
    document_id: int | None = Field(default=None, ge=1, description="限定某篇文档内检索")


class KbSearchHitOut(AppBaseModel):
    """一条命中：原文片段 + 出处 + 相似度。

    出处字段是 RAG 能不能被信任的关键——没有"第几页/哪一节"，
    大模型给出的引用无法回溯核对，运营场景里等于不可用。
    """

    chunk_id: str
    document_id: int
    document_name: str | None = None
    chunk_index: int
    text: str
    similarity: float
    keyword_score: float | None = None
    vector_rank: int | None = Field(default=None, description="向量召回原始排名")
    keyword_rank: int | None = Field(default=None, description="BM25 原始排名")
    rrf_score: float = Field(default=0.0, description="RRF 融合分数")
    page_no: int | None = None
    section_title: str | None = None


class KbSearchOut(AppBaseModel):
    query: str
    top_k: int
    hits: list[KbSearchHitOut] = Field(default_factory=list)


class KbAskIn(AppBaseModel):
    """问答入参：与检索同一套 top_k / document_id 口径，只是多走一步生成。"""

    query: str = Field(min_length=1, max_length=2000, description="自然语言问题")
    top_k: int = Field(
        default=settings.kb_top_k,
        ge=1,
        le=settings.kb_max_top_k,
        description="喂给模型的参考资料条数",
    )
    document_id: int | None = Field(default=None, ge=1, description="限定某篇文档内问答")


class KbAskReferenceOut(AppBaseModel):
    """答案里 [编号] 对应的出处。"""

    ref_no: int
    chunk_id: str
    document_id: int
    document_name: str | None = None
    page_no: int | None = None
    section_title: str | None = None
    similarity: float
    keyword_score: float | None = None
    vector_rank: int | None = None
    keyword_rank: int | None = None
    rrf_score: float = 0.0


class KbAskOut(AppBaseModel):
    query: str
    answer: str
    references: list[KbAskReferenceOut] = Field(default_factory=list)
    answered: bool = Field(description="False 表示没有召回到资料，答案固定为提示语，未经模型生成")
    elapsed_ms: int | None = Field(default=None, description="生成耗时（不含检索）")


class KbIngestOut(AppBaseModel):
    document: KbDocumentOut
    chunk_count: int = Field(description="本次写入向量库的分块数；跳过重复时是旧记录原本的块数")
    elapsed_ms: int = Field(description="入库耗时（含向量化）")
    deduped: bool = Field(
        default=False,
        description="True 表示内容与库里另一篇相同、这次没有重新解析与向量化（没有花 token）",
    )


class KbStatsOut(AppBaseModel):
    """知识库体检面板：台账统计 + 向量库状态 + 嵌入服务可达性。"""

    document_total: int
    document_ready: int
    chunk_total: int
    by_status: dict[str, int]
    vector_count: int
    backend: str
    collection: str
    embedding_model: str
    embedding_dim: int
    embedding_reachable: bool
    embedding_model_installed: bool
    llm_model: str
    llm_ready: bool = Field(description="是否已配置生成端密钥（缺失时 /kb/ask 会直接 503）")
    message: str | None = None


class KbEvalStartIn(AppBaseModel):
    """发起一次评估跑批。

    ``k_sweep`` 会先去重排序并夹进 ``1..KB_MAX_TOP_K``：报表里的 K 对比列要能横着比，
    传 [5,5,5] 或 [0,999] 这种输入进来只会得到一张没有意义的表。
    """

    k: int = Field(
        default=settings.kb_top_k,
        ge=1,
        le=settings.kb_max_top_k,
        description="判定命中所用的检索条数",
    )
    k_sweep: list[int] = Field(
        default_factory=lambda: [3, 5, 10], description="参数对比的 K 列表，自动去重排序"
    )
    retrieval_only: bool = Field(
        default=False, description="只测召回、不调生成模型（省 token，也看不出编造出处）"
    )
    write_file: bool = Field(
        default=False, description="跑完是否覆盖写 eval/检索评估报告.md（默认只回页面，不动文件）"
    )

    @field_validator("k_sweep")
    @classmethod
    def _normalize_sweep(cls, value: list[int]) -> list[int]:
        cleaned = sorted({item for item in value if 1 <= item <= settings.kb_max_top_k})
        if not cleaned:
            raise ValueError(f"k_sweep 需至少包含一个 1..{settings.kb_max_top_k} 之间的取值")
        return cleaned


class KbEvalHitOut(AppBaseModel):
    """召回片段的前端视图。

    库里存的单元格还带 ``text``（片段全文）与 ``parts``（逐分项命中标记），这里刻意不声明：
    ``extra`` 默认忽略，跑批轮询接口每次都返回整份快照，把 10 段全文塞进去只是让每一次
    轮询都多拖几十 KB，而页面上没有地方显示它——要看全文，下载报表。
    """

    chunk_id: str
    document_name: str | None = None
    section_title: str | None = None
    similarity: float
    snippet: str
    expected: bool = Field(description="这一条是不是本题的预期依据（只看片段原文判定）")


class KbEvalRowOut(AppBaseModel):
    """一题的完整记录。``answer`` 在只跑召回时是 None，前端据此决定要不要出回答栏。"""

    id: str
    kind: str
    question: str
    expected_knowledge: str | None = None
    expect_keywords: list[str] = Field(default_factory=list)
    expect_mode: str = "any"
    expect_parts: list[list[str]] | None = None
    review_note: str | None = None
    hit: bool
    first_rank: int | None = Field(
        default=None, description="首个沾到预期依据的片段位次（1 起），整轮召回里都没有则为空"
    )
    full_rank: int | None = Field(
        default=None, description="全部分项都凑齐的最早位次；单部分题与 first_rank 同值"
    )
    part_score: float | None = Field(
        default=None, description="前 K 个片段覆盖了几个分项（0~1），多部分题才有渐变分"
    )
    recall_by_k: dict[str, bool] = Field(default_factory=dict)
    retrieved: list[KbEvalHitOut] = Field(default_factory=list)
    answer: str | None = None
    draft_leaks: list[str] = Field(
        default_factory=list, description="模型原文里资料未给出的出处指针，闸门发送前已替换"
    )
    elapsed_ms: int
    item_id: int = Field(description="t_kb_eval_run_item 行 ID，人工评价接口用它")
    review_ok: bool | None = Field(
        default=None, description="人工评价：None 未评 / True 有依据 / False 无依据"
    )
    review_comment: str | None = None
    reviewed_by: int | None = None
    reviewed_by_name: str | None = Field(
        default=None, description="评价人姓名，取不到时前端退回显示 ID"
    )
    reviewed_at: datetime | None = None


class KbEvalCaseIn(AppBaseModel):
    """新增或整体改一道评估用例。

    ``case_no`` 是唯一且不可改的（见服务层），所以 PUT 也带上它：让"整条替换"的入参与
    表结构同形，比再造一个不含题号的 Patch 少一套字段。
    """

    case_no: str = Field(min_length=1, max_length=16, description="题号，如 Q1；建好后不可改")
    kind: KbEvalKind = Field(default="direct", description="题型: direct/paraphrase/uncovered")
    question: str = Field(min_length=1, max_length=2000, description="题干")
    expected_knowledge: str | None = Field(
        default=None, max_length=512, description="预期依据（资料里的小节标题或要点）"
    )
    expect_keywords: list[str] = Field(
        default_factory=list, max_length=20, description="命中判定关键词，最多 20 个"
    )
    expect_mode: KbEvalExpectMode = Field(default="any", description="any 任一命中 / all 全部命中")
    expect_parts: list[list[str]] | None = Field(
        default=None,
        max_length=6,
        description="多部分题的分项关键词，每项内任一命中即算该项",
    )
    review_note: str | None = Field(default=None, max_length=512, description="人工复核要点")

    @field_validator("case_no")
    @classmethod
    def _normalize_case_no(cls, value: str) -> str:
        if not _CASE_NO_PATTERN.match(value):
            raise ValueError(
                "题号只能由字母、数字、下划线、点或短横线组成，以字母数字开头，不超过 16 位"
            )
        return value

    @field_validator("expect_keywords")
    @classmethod
    def _normalize_keywords(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for word in value:
            text = word.strip()
            if not text:
                continue
            if len(text) > _KEYWORD_MAX_LENGTH:
                raise ValueError(
                    f"判定关键词最长 {_KEYWORD_MAX_LENGTH} 字，过长的关键词只会永远搜不到"
                )
            if text not in cleaned:
                cleaned.append(text)
        return cleaned

    @field_validator("expect_parts")
    @classmethod
    def _normalize_parts(cls, value: list[list[str]] | None) -> list[list[str]] | None:
        """分项每项至少一个关键词、项内去重；不足两项直接拒掉。

        只留一种写法：单部分题走 expect_keywords + expect_mode，让分项表退化成一个分项
        看着无害，但同一条题就有了两个都能说"命中"的地方，报表里分不清按哪个算的。
        """
        if value is None:
            return None
        parts: list[list[str]] = []
        for raw in value:
            cleaned = list(dict.fromkeys(word for word in (kw.strip() for kw in raw) if word))
            if not cleaned:
                raise ValueError("分项判定里不能有空分项：每一部分都要给出至少一个关键词")
            if any(len(word) > _KEYWORD_MAX_LENGTH for word in cleaned):
                raise ValueError(f"分项关键词同样受 {_KEYWORD_MAX_LENGTH} 字上限约束")
            parts.append(cleaned)
        if len(parts) < 2:
            raise ValueError("分项判定至少两部分；只有一部分请改用命中判定关键词")
        return parts

    @model_validator(mode="after")
    def _require_keywords_for_answerable(self) -> KbEvalCaseIn:
        if self.kind == "uncovered":
            if self.expect_parts:
                raise ValueError(
                    "未覆盖题不该有分项判定：它考的是资料里没有时会不会如实说明，"
                    "给不出预期依据，也就没有分项可凑"
                )
            return self
        if self.expect_parts and not self.expect_keywords:
            # 分项关键词的并集就是"这一题沾了一点边的片段"的判据，精度与首个命中位次都从它算，
            # 不必让出题人把同样的词再抄一遍——抄漏一个，precision 就凭空少一块。
            self.expect_keywords = list(
                dict.fromkeys(word for part in self.expect_parts for word in part)
            )
        if not self.expect_keywords:
            raise ValueError(
                "可回答题必须给出至少一个命中判定关键词：命中只看召回片段原文是否含这些词，"
                "没有关键词的题永远判为未命中，命中率会被压成假数字"
            )
        return self


class KbEvalCaseOut(ORMModel):
    id: int
    case_no: str
    kind: str
    question: str
    expected_knowledge: str | None = None
    expect_keywords: list[str] = Field(default_factory=list)
    expect_mode: str = "any"
    expect_parts: list[list[str]] | None = None
    review_note: str | None = None
    created_at: datetime
    updated_at: datetime


class KbEvalReviewIn(AppBaseModel):
    """人工评价回填。``review_ok=null`` 表示撤销评价、把这道题退回"待人工核对"。"""

    review_ok: bool | None = Field(
        default=None, description="True 回答有依据 / False 无依据 / null 撤销评价"
    )
    review_comment: str | None = Field(default=None, max_length=512, description="评价备注")


class KbEvalRunBriefOut(AppBaseModel):
    """历史列表用：带指标不带逐题正文，否则一个列表接口要拖出几十段全文。"""

    run_id: str
    status: Literal["running", "succeeded", "failed"]
    k: int
    generate: bool
    write_file: bool
    created_at: datetime
    finished_at: datetime | None = None
    total: int
    done: int
    summary: dict[str, Any] | None = None
    error: str | None = None


class KbEvalRunOut(AppBaseModel):
    """任务快照。轮询接口每次都返回整份，前端不需要自己拼增量。"""

    run_id: str
    status: Literal["running", "succeeded", "failed"]
    k: int
    k_sweep: list[int]
    generate: bool
    write_file: bool
    created_at: datetime
    finished_at: datetime | None = None
    total: int
    done: int
    current: str | None = Field(default=None, description="正在跑的题目编号")
    stats: dict[str, Any] = Field(default_factory=dict)
    rows: list[KbEvalRowOut] = Field(default_factory=list)
    summary: dict[str, Any] | None = None
    report: str | None = Field(default=None, description="Markdown 全文，页面可直接下载")
    report_path: str | None = None
    error: str | None = None


class KbEvalCompareRowOut(AppBaseModel):
    """同一道题在两次运行里的两份快照。

    两侧各自带题干与判定关键词，不做"当前用例"的合并展示：用例是可以改的，
    对比要看的就是"当时那道题、当时那套关键词"，把题干抽成一列反而把差异藏掉了。
    """

    case_no: str
    left: KbEvalRowOut | None = None
    right: KbEvalRowOut | None = None


class KbEvalCompareOut(AppBaseModel):
    left: KbEvalRunBriefOut
    right: KbEvalRunBriefOut
    rows: list[KbEvalCompareRowOut] = Field(default_factory=list)
