"""向量存储层：Chroma 持久化集合，落 [Chunk 文本, 向量, 元数据] 三元组。

入库三步的第三步。选 Chroma 而不是 FAISS 原始索引：FAISS 只存向量，
命中的 ID 还得回表查原文；Chroma 原生把 documents/metadatas 与向量并排存，
检索命中即可取出原文给大模型，省掉一次回表，也少维护一份旁路存储。

两个必须显式处理的坑（均在本机 chromadb 1.5.9 上实测）：
1. ``get_or_create_collection`` 不传 embedding_function 会静默挂上
   DefaultEmbeddingFunction，首次使用就去下载 onnx 模型 —— 我们永远自带向量，
   所以传一个"被调用就报错"的桩，把这条隐式下载路径彻底堵死；
2. Chroma 的 metadata 不接受 None，页码/标题缺失时必须整个键省略而不是塞 null。

相似度口径：集合用 cosine 空间，Chroma 返回的是距离（相同向量=0，正交=1），
对外统一换算成 1 - 距离，越接近 1 越相似，前端不必再理解距离语义。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass

import chromadb
from chromadb.api.types import Documents, EmbeddingFunction, Embeddings
from chromadb.config import Settings as ChromaSettings

from app.core.config import settings
from app.exceptions import ServiceUnavailableError
from app.services.kb_chunking import Chunk


class _RefusedEmbeddingFunction(EmbeddingFunction[Documents]):
    """占位嵌入函数：我们总是显式传向量，它被调用即说明上层漏传。

    Chroma 1.x 的协议要求 name / get_config / build_from_config 全部实现，
    少一个就判定为 legacy 嵌入函数并打 DeprecationWarning，
    所以这里按新协议把方法补全，而不是依赖基类的 NotImplemented 兜底。
    """

    def __init__(self) -> None:
        pass

    def __call__(self, input: Documents) -> Embeddings:  # noqa: A002  Chroma 协议固定参数名
        raise ServiceUnavailableError(
            "向量必须由 EmbeddingClient 显式提供，禁止触发 Chroma 默认嵌入模型下载"
        )

    @staticmethod
    def name() -> str:
        return "refused"

    @staticmethod
    def build_from_config(config: dict[str, object]) -> _RefusedEmbeddingFunction:
        return _RefusedEmbeddingFunction()

    def get_config(self) -> dict[str, object]:
        return {}

    # 集合固定用 cosine 空间，声明成只支持 cosine：配置与索引空间一旦不一致应立刻报错
    def default_space(self) -> str:
        return "cosine"

    def supported_spaces(self) -> list[str]:
        return ["cosine", "l2", "ip"]


@dataclass(frozen=True)
class VectorHit:
    """一次语义检索命中。similarity 已由距离换算，可直接展示。"""

    chunk_id: str
    document_id: int
    chunk_index: int
    text: str
    similarity: float
    page_no: int | None = None
    section_title: str | None = None
    keyword_score: float | None = None
    vector_rank: int | None = None
    keyword_rank: int | None = None
    rrf_score: float = 0.0


@dataclass(frozen=True)
class StoredChunk:
    """向量库里已存的一个分块（预览用）。没有 similarity，因为它不是检索结果。"""

    chunk_id: str
    chunk_index: int
    text: str
    char_count: int
    page_no: int | None = None
    section_title: str | None = None


def _build_metadata(chunk: Chunk, document_id: int) -> dict[str, str | int]:
    """组装 Chroma 元数据：None 一律省略，空值会让写入整批失败。"""
    metadata: dict[str, str | int] = {
        "document_id": document_id,
        "chunk_index": chunk.index,
        "char_count": chunk.char_count,
    }
    if chunk.page_no is not None:
        metadata["page_no"] = chunk.page_no
    if chunk.section_title:
        metadata["section_title"] = chunk.section_title
    return metadata


def chunk_id_of(document_id: int, index: int) -> str:
    """分块的对外身份证号：``doc{文档 id}c{序号}``。

    确定性 ID 让同一篇重灌走 upsert 覆盖，不会越灌越多；分块正文表不落这一列也能由
    (document_id, chunk_index) 现算，是因为这个式子必须是**唯一**的一份真相——
    两处各写一遍，早晚会写出对不上的 chunk_id。
    """
    return f"doc{document_id}c{index}"


class ChromaVectorStore:
    """Chroma 集合的异步门面。同步调用一律挤到线程，不阻塞 FastAPI 事件循环。"""

    def __init__(
        self,
        *,
        path: str | None = None,
        collection: str | None = None,
        dim: int | None = None,
        model: str | None = None,
    ) -> None:
        self.path = path or settings.chroma_path
        self.collection_name = collection or settings.chroma_collection
        self.dim = dim or settings.embedding_dim
        self.model_name = model or settings.embedding_model
        self._collection = None

    def _sync_collection(self):
        if self._collection is None:
            client = chromadb.PersistentClient(
                path=self.path,
                settings=ChromaSettings(anonymized_telemetry=False, allow_reset=True),
            )
            self._collection = client.get_or_create_collection(
                name=self.collection_name,
                configuration={"hnsw": {"space": "cosine"}},
                embedding_function=_RefusedEmbeddingFunction(),
                # 集合级登记：这批向量由哪个模型产出。维度相同不代表空间相同，
                # bge-m3 与另一个 1024 维模型的余弦分数毫无可比性
                metadata={"embed_model": self.model_name, "embed_dim": self.dim},
            )
        return self._collection

    async def _run(self, func, *args, **kwargs):
        try:
            return await asyncio.to_thread(func, *args, **kwargs)
        except ServiceUnavailableError:
            raise
        except Exception as exc:
            raise ServiceUnavailableError(f"向量库操作失败（{self.path}）：{exc}") from exc

    async def _guard_model(self, collection) -> None:
        """校验集合登记的嵌入模型与当前配置一致。

        只查维度是不够的：换成另一个同维度模型（例如 bge-m3 → 别的 1024 维模型）
        后，新向量会与旧向量混在同一索引里，检索分数看起来正常但完全不可比，
        这种错要在写入前拦住，而不是等运营发现"答案驴唇不对马嘴"再回头查。
        """
        meta = collection.metadata or {}
        stored = meta.get("embed_model")
        existing = int(await self._run(collection.count))
        if stored is None:
            if existing:
                raise ServiceUnavailableError(
                    f"集合 {self.collection_name} 里已有 {existing} 条向量但未登记嵌入模型，"
                    "无法确认它们与当前模型是否同一空间：请清空集合后重新入库"
                )
            # 空集合：直接把当前模型登记上，后续写入就有了比对基准
            await self._run(collection.modify, metadata={"embed_model": self.model_name})
            return
        if stored != self.model_name:
            raise ServiceUnavailableError(
                f"集合 {self.collection_name} 的向量由 {stored} 生成，当前配置是 "
                f"{self.model_name}：换嵌入模型后必须重建集合并重新入库"
            )

    async def ensure_ready(self) -> None:
        """建集合 + 校验模型与维度，供启动时与状态接口调用。"""
        collection = await self._run(self._sync_collection)
        await self._guard_model(collection)
        existing = await self._run(collection.count)
        if existing and self.dim:
            sample = await self._run(lambda: collection.get(limit=1, include=["embeddings"]))
            stored = sample["embeddings"]
            if stored is not None and len(stored) and len(stored[0]) != self.dim:
                raise ServiceUnavailableError(
                    f"集合 {self.collection_name} 已存 {len(stored[0])} 维向量，"
                    f"与当前配置 {self.dim} 维不符：换模型后必须重建集合"
                )

    async def upsert_document(
        self, document_id: int, chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]]
    ) -> int:
        """写入一篇文档的全部分块，返回落库块数。"""
        if len(chunks) != len(vectors):
            raise ServiceUnavailableError(
                f"块数({len(chunks)})与向量数({len(vectors)})不一致，拒绝半写状态"
            )
        if not chunks:
            return 0
        collection = await self._run(self._sync_collection)
        await self._guard_model(collection)
        await self._run(
            collection.upsert,
            ids=[chunk_id_of(document_id, chunk.index) for chunk in chunks],
            embeddings=[list(vector) for vector in vectors],
            documents=[chunk.text for chunk in chunks],
            metadatas=[_build_metadata(chunk, document_id) for chunk in chunks],
        )
        return len(chunks)

    async def search(
        self, query_vector: Sequence[float], *, top_k: int = 5, document_id: int | None = None
    ) -> list[VectorHit]:
        """余弦最近邻检索，可按文档收窄。"""
        collection = await self._run(self._sync_collection)
        total = await self._run(collection.count)
        if total == 0:
            return []
        where = {"document_id": document_id} if document_id is not None else None
        result = await self._run(
            lambda: collection.query(
                query_embeddings=[list(query_vector)],
                n_results=min(top_k, total),
                where=where,
                include=["documents", "metadatas", "distances"],
            )
        )
        ids = result.get("ids", [[]])[0]
        if not ids:
            return []
        documents = result.get("documents", [[]])[0]
        distances = result.get("distances", [[]])[0]
        metadatas = result.get("metadatas", [[]])[0]

        hits: list[VectorHit] = []
        for chunk_id, text, distance, metadata in zip(
            ids, documents, distances, metadatas, strict=False
        ):
            meta = metadata or {}
            hits.append(
                VectorHit(
                    chunk_id=str(chunk_id),
                    document_id=int(meta.get("document_id", 0)),
                    chunk_index=int(meta.get("chunk_index", 0)),
                    text=str(text or ""),
                    similarity=round(1.0 - float(distance), 6),
                    page_no=meta.get("page_no"),
                    section_title=meta.get("section_title"),
                )
            )
        return hits

    async def count_document(self, document_id: int) -> int:
        """一篇文档在向量库里的条数，用来和 t_kb_chunk 的行数对账。

        取 ``ids`` 不取正文与向量：对账只问"有没有少"，把原文搬回来等于重演
        ``list_chunks`` 被弃用的那条慢路径。
        """
        collection = await self._run(self._sync_collection)
        result = await self._run(
            lambda: collection.get(where={"document_id": document_id}, include=[])
        )
        return len(result.get("ids") or [])

    async def list_chunks(self, document_id: int) -> list[StoredChunk]:
        """按文档取回全部已存分块。

        预览接口已经改读 t_kb_chunk（人读台账，翻页与排序都归 MySQL 管），
        这里保留给两件事：把存量块回填进新表，以及在台账为空时人工查库。

        用 ``get`` 而不是 ``query``：这里没有查询向量，要的是"这一篇到底切成了什么"。
        显式不取 embeddings——一次几十块、每块 1024 个浮点，取回来既没人看
        又要把 JSON 序列化一遍，接口响应能胖到兆字节级。
        """
        collection = await self._run(self._sync_collection)
        result = await self._run(
            lambda: collection.get(
                where={"document_id": document_id}, include=["documents", "metadatas"]
            )
        )
        ids = result.get("ids") or []
        if not ids:
            return []
        documents = result.get("documents") or [""] * len(ids)
        metadatas = result.get("metadatas") or [{}] * len(ids)

        chunks: list[StoredChunk] = []
        for chunk_id, text, metadata in zip(ids, documents, metadatas, strict=False):
            meta = metadata or {}
            chunks.append(
                StoredChunk(
                    chunk_id=str(chunk_id),
                    chunk_index=int(meta.get("chunk_index", 0)),
                    text=str(text or ""),
                    char_count=int(meta.get("char_count", len(text or ""))),
                    page_no=meta.get("page_no"),
                    section_title=meta.get("section_title"),
                )
            )
        # Chroma 的 get 不承诺顺序，预览必须按切块序号排，否则人工核对时读不通
        chunks.sort(key=lambda chunk: chunk.chunk_index)
        return chunks

    async def delete_document(self, document_id: int) -> None:
        """按文档清理向量，保证 MySQL 台账删除后索引不留孤块。"""
        collection = await self._run(self._sync_collection)
        await self._run(collection.delete, where={"document_id": document_id})

    async def count(self) -> int:
        collection = await self._run(self._sync_collection)
        return int(await self._run(collection.count))

    async def info(self) -> dict[str, object]:
        return {
            "backend": "chroma",
            "path": self.path,
            "collection": self.collection_name,
            "space": "cosine",
            "index": "hnsw",
            "embed_model": self.model_name,
            "vector_count": await self.count(),
        }
