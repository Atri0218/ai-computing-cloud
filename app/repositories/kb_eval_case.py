"""知识库评估用例仓储。"""

from __future__ import annotations

from sqlalchemy import select

from app.models.kb_eval_case import KbEvalCase
from app.repositories.base import BaseRepository


class KbEvalCaseRepository(BaseRepository[KbEvalCase]):
    """t_kb_eval_case 单表访问。题型口径与跑批归属由 Service 判断。"""

    model = KbEvalCase
    # 题号、题干、预期依据都能拿关键词捞：管理员找一道题时记得的通常是题干里的词
    keyword_fields = ("case_no", "question", "expected_knowledge")

    async def get_by_case_no(self, case_no: str) -> KbEvalCase | None:
        """按题号取一条。题号有唯一约束，幂等种子与新增冲突提示都只查这一次。"""
        rows = await self._session.scalars(
            select(self.model).where(self.model.case_no == case_no).limit(1)
        )
        return rows.first()

    async def list_ordered(self, limit: int | None = None) -> list[KbEvalCase]:
        """按入库顺序取全部用例——跑批就是按这个顺序一题一题跑的。"""
        return await self.list_all(order_by="id", limit=limit)
