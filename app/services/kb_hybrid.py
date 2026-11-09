"""BM25 关键词检索与 RRF 排名融合。

向量检索擅长语义相近，BM25 擅长任务号、设备编码、接口路径等精确词。两路分数不可
直接相加，因此只融合排名：``1 / (k + rank)``。索引从 MySQL 的分块正文构建，避免
再维护一套独立搜索服务；缓存签名变化时自动重建。
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any

import jieba
from rank_bm25 import BM25Plus

from app.db.uow import UnitOfWork
from app.services.kb_vector_store import VectorHit, chunk_id_of

_LATIN_TOKEN = re.compile(r"[a-z][a-z0-9_.:/-]*|\d+(?:\.\d+)?", re.IGNORECASE)
_CJK_SEGMENT = re.compile(r"[\u4e00-\u9fff]+")
_STOP_WORDS = {
    "的",
    "了",
    "和",
    "与",
    "及",
    "或",
    "是",
    "在",
    "中",
    "对",
    "将",
    "请",
    "如何",
    "什么",
    "怎么",
    "为什么",
}


def tokenize(text: str) -> list[str]:
    """中英文混合分词；保留 JOB 编号、设备编码和接口路径等精确 token。"""
    lowered = text.lower()
    tokens = [token for token in _LATIN_TOKEN.findall(lowered) if token not in _STOP_WORDS]
    for segment in _CJK_SEGMENT.findall(lowered):
        for token in jieba.cut_for_search(segment):
            normalized = token.strip().lower()
            if len(normalized) >= 2 and normalized not in _STOP_WORDS:
                tokens.append(normalized)
    return tokens


@dataclass(frozen=True)
class _LexicalRecord:
    hit: VectorHit
    tokens: tuple[str, ...]


class Bm25LexicalStore:
    """带进程级缓存的 BM25 检索器。缓存签名来自 MySQL 分块表。"""

    _lock = asyncio.Lock()
    _signature: tuple[tuple[int, int | None, Any], ...] | None = None
    _records: tuple[_LexicalRecord, ...] = ()

    async def search(
        self,
        uow: UnitOfWork,
        query: str,
        *,
        top_k: int,
        document_id: int | None = None,
    ) -> list[VectorHit]:
        repository = getattr(uow, "kb_chunks", None)
        if repository is None or not hasattr(repository, "lexical_signature"):
            # 单测常用最小 fake UoW；没有分块仓储时由上层保留纯向量检索能力。
            return []
        signature = await repository.lexical_signature()
        if signature != self._signature:
            async with self._lock:
                if signature != self._signature:
                    rows = await repository.list_for_lexical_index()
                    self._records = tuple(
                        _LexicalRecord(
                            hit=VectorHit(
                                chunk_id=chunk_id_of(row.document_id, row.chunk_index),
                                document_id=row.document_id,
                                chunk_index=row.chunk_index,
                                text=row.content,
                                similarity=0.0,
                                page_no=row.page_no,
                                section_title=row.section_title,
                            ),
                            tokens=tuple(tokenize(row.content)),
                        )
                        for row in rows
                    )
                    self._signature = signature

        query_tokens = tokenize(query)
        records = [
            record
            for record in self._records
            if document_id is None or record.hit.document_id == document_id
        ]
        if not query_tokens or not records:
            return []
        bm25 = BM25Plus([list(record.tokens) for record in records])
        scores = bm25.get_scores(query_tokens)
        ranked = sorted(
            ((float(score), record) for score, record in zip(scores, records, strict=True)),
            key=lambda item: item[0],
            reverse=True,
        )
        hits: list[VectorHit] = []
        for rank, (score, record) in enumerate(ranked[:top_k], start=1):
            if score <= 0:
                continue
            hit = record.hit
            hits.append(
                VectorHit(
                    chunk_id=hit.chunk_id,
                    document_id=hit.document_id,
                    chunk_index=hit.chunk_index,
                    text=hit.text,
                    similarity=0.0,
                    page_no=hit.page_no,
                    section_title=hit.section_title,
                    keyword_score=round(score, 6),
                    keyword_rank=rank,
                )
            )
        return hits

    @classmethod
    def clear_cache(cls) -> None:
        cls._signature = None
        cls._records = ()


def rrf_fuse(
    vector_hits: list[VectorHit],
    keyword_hits: list[VectorHit],
    *,
    top_k: int,
    rrf_k: int = 60,
) -> list[VectorHit]:
    """按 RRF 融合两路排名，并保留各自原始排名供 Trace 查看。"""
    merged: dict[str, VectorHit] = {}
    scores: dict[str, float] = {}
    vector_ranks: dict[str, int] = {}
    keyword_ranks: dict[str, int] = {}
    keyword_scores: dict[str, float | None] = {}

    for rank, hit in enumerate(vector_hits, start=1):
        merged[hit.chunk_id] = hit
        scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + 1.0 / (rrf_k + rank)
        vector_ranks[hit.chunk_id] = rank
    for rank, hit in enumerate(keyword_hits, start=1):
        previous = merged.get(hit.chunk_id)
        if previous is None:
            merged[hit.chunk_id] = hit
        scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + 1.0 / (rrf_k + rank)
        keyword_ranks[hit.chunk_id] = rank
        keyword_scores[hit.chunk_id] = hit.keyword_score

    fused: list[VectorHit] = []
    for chunk_id, score in sorted(scores.items(), key=lambda item: item[1], reverse=True):
        hit = merged[chunk_id]
        fused.append(
            VectorHit(
                chunk_id=hit.chunk_id,
                document_id=hit.document_id,
                chunk_index=hit.chunk_index,
                text=hit.text,
                similarity=hit.similarity,
                page_no=hit.page_no,
                section_title=hit.section_title,
                keyword_score=keyword_scores.get(chunk_id),
                vector_rank=vector_ranks.get(chunk_id),
                keyword_rank=keyword_ranks.get(chunk_id),
                rrf_score=round(score, 8),
            )
        )
        if len(fused) >= top_k:
            break
    return fused
