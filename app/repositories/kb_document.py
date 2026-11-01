"""知识库文档台账仓储。"""

from __future__ import annotations

from sqlalchemy import func, select

from app.models.kb_document import KbDocument
from app.repositories.base import BaseRepository


class KbDocumentRepository(BaseRepository[KbDocument]):
    """t_kb_document 单表访问。业务判断留给 Service。"""

    model = KbDocument
    keyword_fields = ("name", "source_path")

    async def get_by_source_path(self, source_path: str) -> KbDocument | None:
        """按源路径查已登记记录，用于"同一文件重灌即覆盖"。"""
        stmt = select(self.model).where(self.model.source_path == source_path)
        return await self._session.scalar(stmt)

    async def get_by_hash(self, source_hash: str) -> KbDocument | None:
        """按内容哈希查"另一条路径上的同一份资料"。

        命中多行时取最早那条：查重要报的是"你这份和库里哪一篇重复"，
        报第一个入库的才符合直觉，也不会因为重灌顺序变化而换一行。
        """
        stmt = (
            select(self.model)
            .where(self.model.source_hash == source_hash)
            .order_by(self.model.id)
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def names_by_ids(self, document_ids: set[int]) -> dict[int, str]:
        """批量取展示名，供检索命中回显出处。

        一次 IN 查询而不是逐条 get：top_k 条命中各查一次会把 N+1 带到检索热路径上。
        返回 dict 的同时也充当"文档是否还存在"的判据——台账删了但向量残留的孤块，
        会在这一步被 Service 识别并过滤掉。
        """
        if not document_ids:
            return {}
        stmt = select(self.model.id, self.model.name).where(self.model.id.in_(document_ids))
        return {
            int(doc_id): str(name) for doc_id, name in (await self._session.execute(stmt)).all()
        }

    async def status_summary(self) -> tuple[int, int, int, dict[str, int]]:
        """一次聚合出（文档总数, 就绪数, 分块总数, 各状态计数），避免状态接口打三次查询。

        group_by 不是可选优化：MySQL 默认 sql_mode=only_full_group_by，
        不带 GROUP BY 的聚合里选状态列会直接报 1140 nonaggregated column。
        """
        stmt = select(self.model.status, func.count(), func.sum(self.model.chunk_count)).group_by(
            self.model.status
        )
        rows = (await self._session.execute(stmt)).all()
        by_status = {str(status): int(count) for status, count, _ in rows}
        total = sum(by_status.values())
        ready = by_status.get("ready", 0)
        chunk_total = int(sum(chunks or 0 for _, _, chunks in rows) or 0)
        return total, ready, chunk_total, by_status
