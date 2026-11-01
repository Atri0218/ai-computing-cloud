"""知识库评估跑批仓储。"""

from __future__ import annotations

from sqlalchemy import select

from app.models.kb_eval_run import KbEvalRun
from app.repositories.base import BaseRepository


class KbEvalRunRepository(BaseRepository[KbEvalRun]):
    """t_kb_eval_run 单表访问。指标计算与报表渲染都在 Service。"""

    model = KbEvalRun

    async def get_by_run_no(self, run_no: str) -> KbEvalRun | None:
        rows = await self._session.scalars(
            select(self.model).where(self.model.run_no == run_no).limit(1)
        )
        return rows.first()

    async def list_recent(self, limit: int = 10) -> list[KbEvalRun]:
        """最近若干次跑批。逐题正文在 t_kb_eval_run_item，列表接口不拖全文。"""
        rows = await self._session.scalars(
            select(self.model).order_by(self.model.id.desc()).limit(limit)
        )
        return list(rows)

    async def list_running(self) -> list[KbEvalRun]:
        """状态仍是 running 的行。启动时用来收尾：进程重启后不可能还有跑批在跑。"""
        rows = await self._session.scalars(
            select(self.model).where(self.model.status == "running").order_by(self.model.id)
        )
        return list(rows)
