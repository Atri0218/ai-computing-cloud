"""知识库评估逐题结果仓储。"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select

from app.models.kb_eval_run_item import KbEvalRunItem
from app.repositories.base import BaseRepository


class KbEvalRunItemRepository(BaseRepository[KbEvalRunItem]):
    """t_kb_eval_run_item 单表访问。判定与评价口径由 Service 负责。"""

    model = KbEvalRunItem

    async def list_by_run(self, run_id: int) -> list[KbEvalRunItem]:
        """按跑批顺序取回逐题结果。入库顺序就是出题顺序，报表与页面都按它排。"""
        rows = await self._session.scalars(
            select(self.model).where(self.model.run_id == run_id).order_by(self.model.id)
        )
        return list(rows)

    async def list_by_run_ids(self, run_ids: Sequence[int]) -> list[KbEvalRunItem]:
        """两次（或多次）跑批的结果一起取，对比接口只为省一次往返。"""
        if not run_ids:
            return []
        rows = await self._session.scalars(
            select(self.model).where(self.model.run_id.in_(list(run_ids))).order_by(self.model.id)
        )
        return list(rows)
