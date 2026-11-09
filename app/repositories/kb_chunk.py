"""知识库分块台账仓储。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import delete, insert, select

from app.models.kb_chunk import KbChunk
from app.repositories.base import BaseRepository


@dataclass(frozen=True)
class ChunkRow:
    """待写入的一条分块。不带 id 与 document_id：归属由调用方按文档整篇替换时给定。"""

    chunk_index: int
    content: str
    char_count: int
    page_no: int | None = None
    section_title: str | None = None


class KbChunkRepository(BaseRepository[KbChunk]):
    """t_kb_chunk 单表访问。切块与状态判断留给 Service。"""

    model = KbChunk

    async def list_by_document(self, document_id: int) -> list[KbChunk]:
        """按序号升序取回一篇的全部分块——人工核对必须按切法的顺序读。"""
        stmt = (
            select(self.model)
            .where(self.model.document_id == document_id)
            .order_by(self.model.chunk_index)
        )
        return list((await self._session.scalars(stmt)).all())

    async def list_for_lexical_index(self) -> list[KbChunk]:
        """按稳定顺序读取全部分块，用于构建进程内 BM25 索引。"""
        stmt = select(self.model).order_by(self.model.document_id, self.model.chunk_index)
        return list((await self._session.scalars(stmt)).all())

    async def lexical_signature(self) -> tuple[tuple[int, int | None, object], ...]:
        """低成本缓存签名：分块新增、删除、替换或更新都会触发重建。"""
        stmt = select(
            self.model.id,
            self.model.document_id,
            self.model.updated_at,
        ).order_by(self.model.id)
        rows = await self._session.execute(stmt)
        return tuple((int(row[0]), int(row[1]), row[2]) for row in rows.all())

    async def delete_by_document(self, document_id: int) -> None:
        await self._session.execute(delete(self.model).where(self.model.document_id == document_id))

    async def replace_document(self, document_id: int, rows: Sequence[ChunkRow]) -> int:
        """整篇替换，返回写入行数。

        先删后插而不是逐条 upsert：文件改版后块数通常会变，只更新前 N 块会把上一次的
        尾巴留在表里，于是"台账 12 块、正文 15 条"这种对不上就是这么造出来的。
        删除与插入之间不提交，所以外层事务里看不到半新半旧的中间态。
        """
        await self.delete_by_document(document_id)
        if not rows:
            return 0
        await self._session.execute(
            insert(self.model),
            [
                {
                    "document_id": document_id,
                    "chunk_index": row.chunk_index,
                    "content": row.content,
                    "char_count": row.char_count,
                    "page_no": row.page_no,
                    "section_title": row.section_title,
                }
                for row in rows
            ],
        )
        return len(rows)
