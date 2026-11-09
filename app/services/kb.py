"""知识库服务：入库编排与语义检索。

第一阶段（文档入库）的落点在这里：
分块 → Embedding 向量化 → 写入 Chroma（文本 + 向量 + 元数据三元组），
台账状态随每一步推进，任一步失败都把原因留在 t_kb_document 上。

事务边界的三个刻意点：
1. UoW 在请求异常时整体回滚，而"失败原因"必须活下来，否则运营只能看到一个 503
   却查不到是哪篇文档哪一步炸的 —— 所以失败路径先在异常里显式 commit 台账，
   再把原异常抛出去让状态码保持诚实，既不吞错误也不丢线索；
2. processing 台账在调用嵌入服务之前就先提交一次，不让 MySQL 事务横跨几十秒的网络调用；
3. 嵌入或写向量中途失败时，把这篇已经写进 Chroma 的部分向量整体删除（补偿）——
   检索只看得到向量库，不看台账状态，留着半成品切片等于往答案里喂未完成的文档。
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import (
    BusinessValidationError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.models.kb_document import KbDocument
from app.repositories.kb_chunk import ChunkRow
from app.schemas.common import Page
from app.schemas.kb import (
    KbAskIn,
    KbAskOut,
    KbAskReferenceOut,
    KbChunkOut,
    KbChunkQualityOut,
    KbChunksOut,
    KbConflictMode,
    KbDocumentOut,
    KbIngestIn,
    KbIngestOut,
    KbSearchHitOut,
    KbSearchIn,
    KbSearchOut,
    KbStatsOut,
)
from app.services.kb_chunking import SUPPORTED_SUFFIXES, Chunk, chunk_document, chunk_quality
from app.services.kb_embedding import EmbeddingClient
from app.services.kb_guard import sanitize_answer
from app.services.kb_hybrid import Bm25LexicalStore, rrf_fuse
from app.services.kb_llm import LlmClient, Reference, build_context, build_messages
from app.services.kb_vector_store import ChromaVectorStore, VectorHit, chunk_id_of

logger = get_logger("kb")

_FILE_TYPES = {
    ".pdf": "pdf",
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
}

# 内容哈希按块读：入库随后还要整篇解析一次，没必要在算哈希时就把 32MB 复制进内存
_HASH_READ_BYTES = 1024 * 1024


def sha256_of(path: Path) -> str:
    """源文件字节的 sha256。取"原始字节"而不是清洗后正文：
    去噪规则改了不该让同一份文件变成"新内容"，那会让查重在每次调整清洗逻辑后失效。
    """
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while piece := handle.read(_HASH_READ_BYTES):
            digest.update(piece)
    return digest.hexdigest()


def _chunk_row(chunk: Chunk) -> ChunkRow:
    """把一次分块结果映射成分块台账行（字段同名，不在此处加工）。"""
    return ChunkRow(
        chunk_index=chunk.index,
        content=chunk.text,
        char_count=chunk.char_count,
        page_no=chunk.page_no,
        section_title=chunk.section_title,
    )


def _duplicate_message(twin: KbDocument) -> str:
    """查重拒绝时的文案必须说清"和哪一篇重复"并给出下一步，只回"内容重复"等于让人重猜。"""
    return (
        f"内容与已入库的「{twin.name}」（文档 {twin.id}）逐字节相同，未重复入库。"
        "要把台账挪到这条路径上请选覆盖；想两篇都留着，请先把文件改名再入库。"
    )


class KbService:
    """知识库业务编排。向量相关依赖都可注入，便于离线测试。"""

    def __init__(
        self,
        uow: UnitOfWork,
        *,
        embedder: EmbeddingClient | None = None,
        store: ChromaVectorStore | None = None,
        llm: LlmClient | None = None,
        lexical_store: Bm25LexicalStore | None = None,
    ) -> None:
        self._uow = uow
        self._embedder = embedder or EmbeddingClient()
        # 集合的模型登记跟着 embedder 走：入库与检索用的是同一个实例，
        # "查询用另一个模型"这类错误就失去了存在的可能
        self._store = store or ChromaVectorStore(model=self._embedder.model)
        self._llm = llm or LlmClient()
        self._lexical_store = lexical_store or Bm25LexicalStore()

    # ------------------------------ 入库 ------------------------------
    async def ingest(self, payload: KbIngestIn, *, user_id: int | None = None) -> KbIngestOut:
        """把一个已存在于服务器磁盘的文档灌进知识库。"""
        path = self._resolve_source(payload.source_path)
        name = (payload.name or path.name).strip() or path.name
        return await self._ingest_path(
            path, name=name, user_id=user_id, on_conflict=payload.on_conflict
        )

    async def reprocess_document(self, document_id: int) -> KbIngestOut:
        """按台账里的原路径，把一篇文档重新解析、重新向量化。

        存在的理由很具体：分块口径（``chunk_size``/``chunk_max_size``）是配置，改了只对
        之后的入库生效，向量库里的存量还是旧切法 —— 预览页的"过大分块"计数就是在点这批
        存量。没有这个接口，唯一的补救是删掉台账再重新导入，而按路径入库的原件可能在
        用户自己的机器上，删了就不一定灌得回来。

        这里必须复用 ``_ingest_path`` 而不是写第二套流程："重新入库"与"首次入库"一旦
        有逻辑分叉，重试成功的文档就会和正常入库的文档长得不一样，而没人会去比对两者的
        元数据。同路径命中同一行台账，所以是就地覆盖，不产生第二条记录。
        """
        doc = await self._uow.kb_documents.get_or_raise(document_id, "知识库文档")
        # 走 _resolve_source：路径入库时怎么校验的，重灌就怎么校验，两处规则不许漂移
        path = self._resolve_source(doc.source_path)
        return await self._ingest_path(path, name=doc.name, user_id=doc.created_by)

    async def ingest_upload(
        self,
        *,
        filename: str,
        content: bytes,
        user_id: int | None = None,
        on_conflict: KbConflictMode = "error",
    ) -> KbIngestOut:
        """接收上传文件：先落到受控目录，再走同一条入库链路。

        文件名只取最后一段并剔除路径分隔符，防止 "../" 之类穿越到上传目录之外；
        落盘后仍然走 _ingest_path，避免"上传"和"路径"两套入库逻辑各自漂移。
        查重判定也只有一处（在 _ingest_path 里），所以这里允许先落盘再判定：
        内容重复时把刚落的副本回收，不让 data/uploads 攒下一堆进不了库的同款文件。
        """
        safe_name = Path(filename).name
        suffix = Path(safe_name).suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            raise BusinessValidationError(
                f"不支持的文件类型 {suffix or '（无扩展名）'}，"
                f"可用：{', '.join(SUPPORTED_SUFFIXES)}"
            )
        if not content:
            raise BusinessValidationError("上传内容为空")
        # 同名文件加时间戳后缀而不是覆盖：台账以绝对路径为唯一键，
        # 直接覆盖会让旧版本的向量归属到一次新的入库上，历史版本无从追溯。
        stem, stamp = Path(safe_name).stem, int(time.time())
        # 建目录与落盘都是同步 IO，丢进线程：几十 MB 的写盘足以让整个 worker
        # 在事件循环里僵住，期间其它请求只能排队。
        candidate = await asyncio.to_thread(
            lambda: self._write_upload(stem=stem, suffix=suffix, stamp=stamp, content=content)
        )
        try:
            result = await self._ingest_path(
                candidate, name=safe_name, user_id=user_id, on_conflict=on_conflict
            )
        except ConflictError:
            # 同内容的副本没有入库，留在磁盘上只是"为什么 uploads 里有六个同名文件"的源头
            await asyncio.to_thread(self._discard_upload_copy, str(candidate))
            raise
        if result.deduped:
            await asyncio.to_thread(self._discard_upload_copy, str(candidate))
        return result

    @staticmethod
    def _write_upload(*, stem: str, suffix: str, stamp: int, content: bytes) -> Path:
        target_dir = Path(settings.kb_upload_path)
        target_dir.mkdir(parents=True, exist_ok=True)
        candidate = target_dir / f"{stem}_{stamp}{suffix}"
        candidate.write_bytes(content)
        return candidate

    async def _ingest_path(
        self,
        path: Path,
        *,
        name: str,
        user_id: int | None,
        on_conflict: KbConflictMode = "error",
    ) -> KbIngestOut:
        started = time.perf_counter()
        file_type = _FILE_TYPES.get(path.suffix.lower(), "text")

        # 先确认嵌入服务可用，再动台账和向量库。入库的补偿逻辑会把这篇的旧向量整体删掉
        # （半成品不能进检索），所以"连不上 Ollama"如果等到那一步之后才暴露，代价是把一篇
        # 本来 ready、正被检索命中的文档摘成 failed。Ollama 在这类部署里不会自启，
        # 这不是假想故障：提前一次 /api/tags 换掉的是"重试反而弄坏现网资料"。
        await self._require_embedder()

        # 排在解析之前：查重只需要字节，而重复的那一篇根本不该付一次 pypdf 与分块的钱
        source_hash = await asyncio.to_thread(sha256_of, path)

        doc = await self._uow.kb_documents.get_by_source_path(str(path))
        # 查重只在"这条路径没登记过"时做：同路径重灌是更新自己，哈希必然与自己相同，
        # 让它进判定就等于每次点「重新入库」都跟自己做一次重复内容确认。
        twin: KbDocument | None = None
        if doc is None:
            twin = await self._uow.kb_documents.get_by_hash(source_hash)
            if twin is not None:
                if on_conflict == "error":
                    raise ConflictError(_duplicate_message(twin))
                if on_conflict == "skip":
                    return self._deduped_out(twin, started)
                # overwrite 不在这里动手，见下面写完之后的注释

        # pypdf 解析与分块都是 CPU/IO 密集同步操作，放线程里跑，
        # 否则一个 8 页 PDF 会把整个事件循环卡住，期间所有请求排队。
        chunks: list[Chunk] = await asyncio.to_thread(
            lambda: chunk_document(
                path,
                size=settings.chunk_size,
                min_size=settings.chunk_min_size,
                max_size=settings.chunk_max_size,
                overlap=settings.chunk_overlap,
            )
        )
        if not chunks:
            raise BusinessValidationError("文档切分后没有有效内容，无需入库")

        if doc is None:
            doc = KbDocument(
                name=name,
                source_path=str(path),
                file_type=file_type,
                source_hash=source_hash,
                status="processing",
                embed_model=self._embedder.model,
                embed_dim=self._embedder.dim,
                created_by=user_id,
            )
            doc = await self._uow.kb_documents.add(doc)
        else:
            doc.name = name
            doc.file_type = file_type
            doc.source_hash = source_hash
            doc.status = "processing"
            doc.error_message = None
            doc.embed_model = self._embedder.model
            doc.embed_dim = self._embedder.dim
            await self._uow.kb_documents.add(doc)  # flush，拿到 id 才能拼确定性 chunk_id

        # processing 先落一次事务再去做嵌入：一次入库要调 Ollama 逐块算向量，
        # 短则几秒长则几十秒，不提交就等于把 MySQL 事务横跨整个网络调用开着。
        # 提交之后，进程中途被杀也留得下一条 processing 台账，而不是什么都没有。
        await self._uow.commit()

        twin_path: str | None = None
        try:
            await self._store.ensure_ready()
            vectors = await self._embedder.embed([chunk.text for chunk in chunks])
            # 先清旧块：文件改版后分块数通常会变，只 upsert 会留下上一次的多尾巴，
            # 检索时那些尾巴还能命中，等于在往答案里喂已删除的内容。
            await self._store.delete_document(doc.id)
            written = await self._store.upsert_document(doc.id, chunks, vectors)
            # 分块正文与向量写在同一次提交里：两者出自同一份切块结果，拆开写就会出现
            # "预览里读得到、检索查不到"或者反过来——两种都比少一个表难解释得多。
            await self._uow.kb_chunks.replace_document(
                doc.id, [_chunk_row(chunk) for chunk in chunks]
            )

            doc.chunk_count = written
            doc.char_count = sum(chunk.char_count for chunk in chunks)
            doc.status = "ready"
            doc.error_message = None
            await self._uow.kb_documents.add(doc)
            if twin is not None:
                # 覆盖动手的时机挑在这里：新内容已经完整落库，此时才摘同内容的旧行。
                # 反过来先删后写的话，一次嵌入失败就变成"旧的没了、新的也没进来"。
                twin_path = twin.source_path
                await self._purge(twin)
            await self._uow.commit()
        except Exception as exc:
            doc.status = "failed"
            doc.error_message = str(exc)[:512]
            await self._uow.kb_documents.add(doc)
            # 补偿：upsert 到一半失败时 Chroma 里已经写进了部分向量，而检索只看向量库、
            # 不看台账状态，那些"半成品切片"照样会被命中并喂进答案。把这篇的向量整体删掉，
            # 让 failed 的文档在检索面前彻底不存在。删不动只记日志，不能盖掉真正的失败原因。
            # 分块正文跟着一起退场，否则重灌失败会把旧版正文留在表里，预览读到的是一份
            # 检索已经取不到的内容。
            try:
                await self._uow.kb_chunks.delete_by_document(doc.id)
            except Exception:  # noqa: BLE001 补偿失败只影响整洁度，主因仍要原样抛出
                logger.warning("入库失败后的分块正文补偿未成功，文档 %s 可能残留旧块", doc.id)
            try:
                await self._store.delete_document(doc.id)
            except Exception:  # noqa: BLE001 补偿失败只影响整洁度，主因仍要原样抛出
                logger.warning("入库失败后的向量补偿未成功，文档 %s 可能残留部分向量", doc.id)
            # 把失败原因落库后再抛：这一步 commit 之后异常继续冒泡，
            # UoW 的回滚只会作用在新事务上，不会抹掉刚写下的失败记录。
            await self._uow.commit()
            raise

        if twin_path:
            # 文件回收一律排在提交之后：理由与 delete_document 相同——事务没成就不动人家的文件
            await asyncio.to_thread(self._discard_upload_copy, twin_path)

        return KbIngestOut(
            document=KbDocumentOut.model_validate(doc),
            chunk_count=written,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )

    def _deduped_out(self, doc: KbDocument, started: float) -> KbIngestOut:
        """查重跳过时的出参：台账原样回显，``deduped`` 让前端把"这次没重算向量"说清楚。"""
        return KbIngestOut(
            document=KbDocumentOut.model_validate(doc),
            chunk_count=doc.chunk_count,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            deduped=True,
        )

    async def _require_embedder(self) -> None:
        """嵌入服务不可用时立刻拒绝入库，不留半成品台账。

        "没启动"和"没拉模型"要分开说：前者让人去 ``ollama serve``，后者去
        ``ollama pull``，合并成一句"服务不可用"两种排查都会走一遍弯路。
        """
        reachable, installed = await self._embedder.probe()
        if not reachable:
            raise ServiceUnavailableError(
                f"嵌入服务不可达（{settings.ollama_base_url}），请先执行 ollama serve"
            )
        if not installed:
            model = settings.embedding_model
            raise ServiceUnavailableError(f"模型 {model} 未安装，请先执行 ollama pull {model}")

    def _resolve_source(self, raw: str) -> Path:
        path = Path(raw)
        if not path.is_absolute():
            raise BusinessValidationError("source_path 需要服务器上的绝对路径")
        if not path.exists():
            raise NotFoundError("文档文件")
        if path.suffix.lower() not in SUPPORTED_SUFFIXES:
            raise BusinessValidationError(
                f"不支持的文件类型 {path.suffix}，可用：{', '.join(SUPPORTED_SUFFIXES)}"
            )
        return path

    # ------------------------------ 检索 ------------------------------
    async def search(self, payload: KbSearchIn) -> KbSearchOut:
        """问题 → 向量/BM25 候选 → RRF 融合 → 带出处和两路排名的命中列表。"""
        hits, names = await self.retrieve(payload.query, payload.top_k, payload.document_id)
        return KbSearchOut(
            query=payload.query,
            top_k=payload.top_k,
            hits=[
                KbSearchHitOut(
                    chunk_id=hit.chunk_id,
                    document_id=hit.document_id,
                    document_name=names.get(hit.document_id),
                    chunk_index=hit.chunk_index,
                    text=hit.text,
                    similarity=hit.similarity,
                    keyword_score=hit.keyword_score,
                    vector_rank=hit.vector_rank,
                    keyword_rank=hit.keyword_rank,
                    rrf_score=hit.rrf_score,
                    page_no=hit.page_no,
                    section_title=hit.section_title,
                )
                for hit in hits
            ],
        )

    async def retrieve(
        self, query: str, top_k: int, document_id: int | None
    ) -> tuple[list[VectorHit], dict[int, str]]:
        """召回并剔除孤块。search、ask 与 chat 共用，避免各链路的过滤规则自行漂移。

        对外公开是因为对话助手必须用同一个模型、同一套过滤做检索：
        复制一份检索逻辑就等于允许"知识库能查到、聊天查不到"这种差异存在。
        """
        mode = settings.kb_retrieval_mode.strip().lower()
        if mode not in {"vector", "keyword", "hybrid"}:
            raise BusinessValidationError(f"未知 RAG 检索模式：{mode}")

        vector_hits: list[VectorHit] = []
        keyword_hits: list[VectorHit] = []
        if mode in {"vector", "hybrid"}:
            candidate_k = (
                min(settings.kb_max_top_k, max(top_k, settings.kb_vector_candidates))
                if mode == "hybrid"
                else top_k
            )
            query_vector = await self._embedder.embed_one(query)
            vector_hits = await self._store.search(
                query_vector,
                top_k=candidate_k,
                document_id=document_id,
            )
        if mode in {"keyword", "hybrid"}:
            candidate_k = (
                min(settings.kb_max_top_k, max(top_k, settings.kb_keyword_candidates))
                if mode == "hybrid"
                else top_k
            )
            keyword_hits = await self._lexical_store.search(
                self._uow,
                query,
                top_k=candidate_k,
                document_id=document_id,
            )

        candidates = [*vector_hits, *keyword_hits]
        if not candidates:
            return [], {}
        names = await self._uow.kb_documents.names_by_ids({hit.document_id for hit in candidates})
        # 台账里查不到的命中必须丢弃：那是一条已被删除、但向量还残留在库里的孤块，
        # 把"已删除文档"的内容检索出来给大模型，等于绕过了数据的生命周期。
        vector_hits = [hit for hit in vector_hits if hit.document_id in names]
        keyword_hits = [hit for hit in keyword_hits if hit.document_id in names]
        if mode == "vector":
            hits = [
                VectorHit(
                    chunk_id=hit.chunk_id,
                    document_id=hit.document_id,
                    chunk_index=hit.chunk_index,
                    text=hit.text,
                    similarity=hit.similarity,
                    page_no=hit.page_no,
                    section_title=hit.section_title,
                    vector_rank=rank,
                )
                for rank, hit in enumerate(vector_hits[:top_k], start=1)
            ]
        elif mode == "keyword":
            hits = rrf_fuse(
                [],
                keyword_hits,
                top_k=top_k,
                rrf_k=settings.kb_rrf_k,
            )
        else:
            hits = rrf_fuse(
                vector_hits,
                keyword_hits,
                top_k=top_k,
                rrf_k=settings.kb_rrf_k,
            )
        return hits, names

    # ------------------------------ 问答（RAG 生成端） ------------------------------
    async def ask(self, payload: KbAskIn) -> KbAskOut:
        """检索 + 生成：把召回的原文片段连同出处交给大模型，答案必须带引用编号。

        召回为空时不调模型 —— 没有出处的答案在运营场景里不可信，
        直接如实回一句比让模型自由发挥更有价值，也省下一次计费。
        """
        hits, names = await self.retrieve(payload.query, payload.top_k, payload.document_id)
        if not hits:
            return KbAskOut(
                query=payload.query,
                answer="知识库中没有检索到相关内容，无法回答。请先入库相关文档，或换一种问法。",
                references=[],
                answered=False,
            )

        references = [
            Reference(
                no=index,
                document_name=names.get(hit.document_id, f"文档 {hit.document_id}"),
                text=hit.text,
                page_no=hit.page_no,
                section_title=hit.section_title,
            )
            for index, hit in enumerate(hits, start=1)
        ]
        started = time.perf_counter()
        context = build_context(references)
        answer = await self._llm.chat(build_messages(question=payload.query, context=context))
        # 提示词管不住的那一层在这里补：资料里逐字没有的页面名/接口名不能活着出去当出处
        answer, _ = sanitize_answer(answer, context)
        return KbAskOut(
            query=payload.query,
            answer=answer,
            references=[
                KbAskReferenceOut(
                    ref_no=ref.no,
                    chunk_id=hit.chunk_id,
                    document_id=hit.document_id,
                    document_name=names.get(hit.document_id),
                    page_no=hit.page_no,
                    section_title=hit.section_title,
                    similarity=hit.similarity,
                    keyword_score=hit.keyword_score,
                    vector_rank=hit.vector_rank,
                    keyword_rank=hit.keyword_rank,
                    rrf_score=hit.rrf_score,
                )
                for ref, hit in zip(references, hits, strict=True)
            ],
            answered=True,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )

    # ------------------------------ 台账 ------------------------------
    async def list_documents(
        self,
        pagination: PaginationParams,
        *,
        status: str | None = None,
        keyword: str | None = None,
    ) -> Page[KbDocumentOut]:
        rows, total = await self._uow.kb_documents.paginate(
            filters={"status": status},
            keyword=keyword,
            offset=pagination.offset,
            limit=pagination.page_size,
            order_by="-id",
        )
        return Page[KbDocumentOut](
            items=[KbDocumentOut.model_validate(row) for row in rows],
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    async def get_document(self, document_id: int) -> KbDocumentOut:
        doc = await self._uow.kb_documents.get_or_raise(document_id, "知识库文档")
        return KbDocumentOut.model_validate(doc)

    async def list_chunks(self, document_id: int) -> KbChunksOut:
        """取回一篇文档的分块正文（t_kb_chunk），用来人工核对切块质量。

        台账块数、正文行数、向量条数不等时**不报错**，三个数一起给：
        这个页面正是用来看"三处有没有漂移"的，把它做成异常反而看不见病因。

        长度分布按**当前**配置的区间现算，回显的是台账里当初的切法有没有过时。
        """
        doc = await self._uow.kb_documents.get_or_raise(document_id, "知识库文档")
        rows = await self._uow.kb_chunks.list_by_document(doc.id)
        vector_count = await self._store.count_document(doc.id)
        if len(rows) != doc.chunk_count or vector_count != len(rows):
            logger.warning(
                "文档 %s 台账记 %s 块、分块正文 %s 行、向量库 %s 条，三处不一致",
                doc.id,
                doc.chunk_count,
                len(rows),
                vector_count,
            )
        return KbChunksOut(
            document_id=doc.id,
            document_name=doc.name,
            status=doc.status,
            expected_chunk_count=doc.chunk_count,
            vector_chunk_count=vector_count,
            chunks=[
                KbChunkOut(
                    # 不落列也能算出来：chunk_id 的式子只有 chunk_id_of() 一份
                    chunk_id=chunk_id_of(doc.id, row.chunk_index),
                    chunk_index=row.chunk_index,
                    text=row.content,
                    char_count=row.char_count,
                    page_no=row.page_no,
                    section_title=row.section_title,
                )
                for row in rows
            ],
            # 用当前配置去量存量的块：list_by_document 按 chunk_index 升序，越界下标直接能定位到块。
            # 这一项回答的是"这篇还是不是按现在的口径切的"，所以必须跟着 settings 走，
            # 而不是把台账里当初的口径回显出来 —— 那样永远健康，也就永远看不出问题。
            quality=(
                None
                if not rows
                else KbChunkQualityOut.model_validate(
                    asdict(
                        chunk_quality(
                            [row.char_count for row in rows],
                            min_size=settings.chunk_min_size,
                            max_size=settings.chunk_max_size,
                        )
                    )
                )
            ),
        )

    async def _purge(self, doc: KbDocument) -> None:
        """摘掉一篇文档在三处的痕迹：向量、分块正文、台账行。不提交，提交点交给调用方。

        顺序是有意的：向量先删。MySQL 那两步失败会整体回滚，台账与正文都还在；
        反过来（台账没了、向量还在）留下的孤块会被检索照常命中，等于让已删除文档
        的内容继续出现在答案里，而那种答案看起来完全正常。
        """
        await self._store.delete_document(doc.id)
        await self._uow.kb_chunks.delete_by_document(doc.id)
        await self._uow.kb_documents.delete(doc)

    async def delete_document(self, document_id: int) -> dict[str, Any]:
        """删台账 + 清向量与分块正文 + 回收上传副本，一起消失，不留孤儿向量与垃圾文件。

        文件放在 commit 之后删：反过来会出现"台账还在、原件没了"的假象，
        而重灌恰好需要那份原件。副本没删掉只记日志，不回滚已经成功的台账删除。
        """
        doc = await self._uow.kb_documents.get_or_raise(document_id, "知识库文档")
        # 路径与块数先取出来：删除并提交之后再回读这个对象，面对的是一个已经不存在的行
        doc_id, chunks, source_path = doc.id, doc.chunk_count, doc.source_path
        await self._purge(doc)
        await self._uow.commit()
        removed_file = await asyncio.to_thread(self._discard_upload_copy, source_path)
        return {"deleted": doc_id, "removed_chunks": chunks, "removed_file": removed_file}

    @staticmethod
    def _discard_upload_copy(source_path: str) -> bool:
        """只回收服务端自己落盘的上传副本。

        按路径入库指向的是用户放在服务器上的原件，删文档等于删人家的源文件——
        所以判定标准只有一条：解析后的真实路径必须落在上传目录之内。
        """
        path = Path(source_path)
        upload_dir = Path(settings.kb_upload_path)
        try:
            path.resolve().relative_to(upload_dir.resolve())
        except (OSError, ValueError):
            return False
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("上传副本删除失败，需要手工清理：%s", path)
            return False
        return True

    async def stats(self) -> KbStatsOut:
        """状态面板。嵌入服务连不上时不抛异常，而是把不可用的原因如实写进字段。

        这里吞异常是有意的：状态接口正是用来回答"现在能不能用"的，
        让它 503 只会让前端拿不到任何信息。
        """
        total, ready, chunk_total, by_status = await self._uow.kb_documents.status_summary()
        try:
            vector_count = await self._store.count()
        except ServiceUnavailableError:
            vector_count = 0
        reachable, installed = await self._embedder.probe()
        problems: list[str] = []
        if not reachable:
            problems.append(
                f"Ollama 未响应（{settings.ollama_base_url}），入库与检索都需要先执行 ollama serve"
            )
        elif not installed:
            problems.append(
                f"模型 {settings.embedding_model} 未安装，"
                f"需执行 ollama pull {settings.embedding_model}"
            )
        if not settings.dashscope_api_key:
            problems.append(
                f"未配置 {settings.llm_model} 的 DASHSCOPE_API_KEY，/kb/ask 生成端不可用"
                "（检索不受影响）"
            )
        message = "；".join(problems) or None
        return KbStatsOut(
            document_total=total,
            document_ready=ready,
            chunk_total=chunk_total,
            by_status=by_status,
            vector_count=vector_count,
            backend="chroma",
            collection=settings.chroma_collection,
            embedding_model=settings.embedding_model,
            embedding_dim=settings.embedding_dim,
            embedding_reachable=reachable,
            embedding_model_installed=installed,
            llm_model=settings.llm_model,
            llm_ready=bool(settings.dashscope_api_key),
            message=message,
        )
