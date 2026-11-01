"""把 B2 新增的两处结构补齐到已有台账：t_kb_document.source_hash 与 t_kb_chunk。

用法：
  uv run python scripts/kb_backfill.py            # 只补空着的部分，可反复执行
  uv run python scripts/kb_backfill.py --dry-run  # 先看会补什么，不写库
  uv run python scripts/kb_backfill.py --force    # 已有值也按当前文件与向量库重写

前置条件：MySQL 可用并已 alembic upgrade head。不需要 ollama serve。

不重新向量化：分块正文直接取 Chroma 里存的 documents，哈希直接读源文件字节，
所以这个脚本既不调嵌入服务也不花 token。要按新切块口径重切，用的是
POST /api/v1/kb/documents/{id}/reprocess（或 scripts/kb_ingest.py），不是这里。

源文件已不在磁盘上的台账，哈希只能留空——空值不参与查重，这是如实记录
"这份资料从哪来的已经不知道了"，不是要修的缺陷。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from app.core.config import get_settings
from app.db.session import dispose_engine, get_session_factory, init_engine
from app.db.uow import UnitOfWork
from app.repositories.kb_chunk import ChunkRow
from app.services.kb import sha256_of
from app.services.kb_vector_store import ChromaVectorStore, StoredChunk


def _row(chunk: StoredChunk) -> ChunkRow:
    return ChunkRow(
        chunk_index=chunk.chunk_index,
        content=chunk.text,
        char_count=chunk.char_count,
        page_no=chunk.page_no,
        section_title=chunk.section_title,
    )


def _digest_if_present(path: Path) -> str | None:
    """源文件在就算哈希，不在就返回 None。

    stat 与读放在一起丢进线程：async 函数里直接 ``path.exists()`` 是在事件循环上摸文件系统，
    而这两步本来就是同一次判断，拆开写只会各冒一次阻塞风险。
    """
    if not path.exists():
        return None
    return sha256_of(path)


async def _backfill_one(document_id: int, *, force: bool, dry_run: bool) -> list[str]:
    """补一篇。返回给人看的说明行；一篇一个连接，dry-run 只回滚不提交。"""
    notes: list[str] = []
    async with get_session_factory()() as session:
        uow = UnitOfWork(session)
        doc = await uow.kb_documents.get_or_raise(document_id, "知识库文档")

        if force or not doc.source_hash:
            path = Path(doc.source_path)
            digest = await asyncio.to_thread(_digest_if_present, path)
            if digest is None:
                notes.append("  哈希：源文件不在了，保持空值")
            else:
                doc.source_hash = digest
                notes.append(f"  哈希：{digest[:12]}…")
        else:
            notes.append("  哈希：已有，不动")

        existing = await uow.kb_chunks.count(document_id=doc.id)
        if force or not existing:
            # 集合的模型/维度按台账登记的值构造：回填只是把已存的文本搬进表里，
            # 拿当前配置去开集合会在换过模型之后被 _guard_model 判成"必须重建集合"，
            # 而那与本次要做的事毫无关系。
            store = ChromaVectorStore(model=doc.embed_model, dim=doc.embed_dim)
            stored = await store.list_chunks(doc.id)
            if not stored:
                notes.append(
                    f"  正文：向量库里查不到这篇的块（台账记 {doc.chunk_count} 块），需要重灌"
                )
            else:
                if len(stored) != doc.chunk_count:
                    notes.append(
                        f"  正文：向量库 {len(stored)} 条 ≠ 台账 {doc.chunk_count} 块，"
                        "按向量库为准写入（差的那几块检索已经查不到）"
                    )
                written = await uow.kb_chunks.replace_document(doc.id, [_row(c) for c in stored])
                notes.append(f"  正文：写入 {written} 行")
        else:
            notes.append(f"  正文：已有 {existing} 行，不动")

        if dry_run:
            await session.rollback()
            notes.append("  （dry-run，未写库）")
        else:
            await uow.commit()
    return notes


async def main() -> int:
    parser = argparse.ArgumentParser(description="知识库哈希与分块正文回填")
    parser.add_argument("--dry-run", action="store_true", help="只报告将补什么，不写库")
    parser.add_argument(
        "--force", action="store_true", help="已有值也按当前文件与向量库重写（仍然幂等）"
    )
    args = parser.parse_args()

    settings = get_settings()
    await init_engine()
    try:
        async with get_session_factory()() as session:
            docs = await UnitOfWork(session).kb_documents.list_all(order_by="id")
        if not docs:
            print("台账为空，没有需要回填的文档")
            return 0
        print(f"待检查 {len(docs)} 篇，向量库 {settings.chroma_path}")
        for doc in docs:
            print(f"[{doc.id}] {doc.name} status={doc.status} 台账 {doc.chunk_count} 块")
            for note in await _backfill_one(doc.id, force=args.force, dry_run=args.dry_run):
                print(note)
    finally:
        await dispose_engine()
    print("回填结束：查重与分块预览现在读的是这两处新结构。", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
