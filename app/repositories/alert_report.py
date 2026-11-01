"""报障工单 Repository。"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.sql import ColumnElement

from app.models.alert_report import AlertReport
from app.models.compute_job import ComputeJob
from app.models.device import Device
from app.repositories.base import BaseRepository


class AlertReportRepository(BaseRepository[AlertReport]):
    """客户报障工单数据访问。"""

    model = AlertReport
    keyword_fields = ("content",)

    def _keyword_extras(self, text: str) -> list[ColumnElement[bool]]:
        """按任务编号或设备编码搜报障：两个标识分别落在 t_compute_job 与 t_device 上。

        客户手里只有任务编号，运维手里只有设备编码，都不能让他们去记内部 id。
        同 ``AlertRepository`` 的口径：用 IN 子查询而不是 JOIN，count 才不需要 distinct。
        """
        return [
            AlertReport.job_id.in_(
                select(ComputeJob.id).where(self.keyword_like(ComputeJob.job_no, text))
            ),
            AlertReport.device_id.in_(
                select(Device.id).where(self.keyword_like(Device.device_code, text))
            ),
        ]

    async def find_pending(self, job_id: int) -> AlertReport | None:
        """取某任务当前的待分诊报障（同任务只允许一条，重复报障在 Service 处挡下）。"""
        stmt = select(AlertReport).where(
            AlertReport.job_id == job_id, AlertReport.status == "pending"
        )
        return await self._session.scalar(stmt)

    async def count_pending(self) -> int:
        """待分诊报障数，分诊台的待办角标用它。"""
        total = await self._session.scalar(
            select(func.count()).select_from(AlertReport).where(AlertReport.status == "pending")
        )
        return int(total or 0)
