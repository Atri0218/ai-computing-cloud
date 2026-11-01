"""报障工单服务：客户提交 -> 运维分诊（转告警或驳回）。

方向是单向的：这张表只往外产出 ``t_alert``，不会被告警反向创建，
也未分诊的报障不计入告警的未闭环数 —— 待办和故障是两件事。
"""

from __future__ import annotations

from datetime import datetime

from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import ConflictError, NotFoundError
from app.models.alert import Alert
from app.models.alert_report import AlertReport
from app.schemas.alert_report import (
    AlertReportCreate,
    AlertReportOut,
    AlertReportRejectIn,
    AlertReportTriageIn,
)
from app.schemas.common import Page
from app.services.alert import to_alert_out


def ensure_report_actionable(current: str) -> None:
    """报障状态机：``pending`` 才能转告警或驳回，终态不重开、不覆盖。

    和 ``ensure_alert_closable`` 同一个理由：``handler_id`` / ``alert_id`` 记的是
    "谁在什么时候把它变成了什么"，允许回退等于擦掉留痕，还会让一条报障对应对两张
    告警。现象再次发生应当让客户再报一条新的，历史留在台账上。
    """
    if current != "pending":
        raise ConflictError(f"报障已处理({current})，不能重复分诊或回退为待分诊")


class AlertReportService:
    """报障业务：提交、分页读取、分诊转告警、驳回。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def create_report(
        self, payload: AlertReportCreate, *, scope: int | None
    ) -> AlertReportOut:
        """客户报障：归属客户从任务派生，入参里没有 customer_id 可以顶名。

        别人名下的任务按「不存在」拒（10004），与客户读任务详情时 ``assert_owner``
        同一个口径 —— 报障接口不该成为探测他人 job_id 是否存在的手段。
        """
        job = await self._uow.jobs.get_or_raise(payload.job_id, "任务")
        if scope is not None and job.customer_id != scope:
            raise NotFoundError("任务")
        # 同一任务只留一条待办：客户连点会堆出一排重复报障，分诊台第一屏就废了
        pending = await self._uow.alert_reports.find_pending(job.id)
        if pending is not None:
            raise ConflictError(f"任务 {job.job_no} 已有待分诊报障，请等运维处理后再报")
        report = await self._uow.alert_reports.add(
            AlertReport(job_id=job.id, customer_id=job.customer_id, content=payload.content)
        )
        await self._uow.commit()
        return (await self._decorate([report]))[0]

    async def list_reports(
        self,
        pagination: PaginationParams,
        *,
        scope: int | None,
        job_id: int | None = None,
        status: str | None = None,
        keyword: str | None = None,
    ) -> Page[AlertReportOut]:
        """报障列表。``scope`` 非空即客户身份，只看自己名下的工单。"""
        items, total = await self._uow.alert_reports.paginate(
            filters={"customer_id": scope, "job_id": job_id, "status": status},
            keyword=keyword,
            offset=pagination.offset,
            limit=pagination.limit,
        )
        return Page(
            items=await self._decorate(items),
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    async def triage(
        self, report_id: int, handler_id: int, payload: AlertReportTriageIn
    ) -> AlertReportOut:
        """分诊转告警：建告警与回写工单在同一条事务里提交。

        拆成两次提交会留下"告警已生成、工单还是待分诊"的孤儿——运维再点一次就生成
        第二条。``alert_time`` 取分诊时刻：客户报障可能几小时后才被看到，用报障时间
        会把运维的实际响应时长在告警台账上抹掉，``-alert_time`` 排序也会插错位置。
        """
        report = await self._uow.alert_reports.get_or_raise(report_id, "报障")
        ensure_report_actionable(report.status)
        device = await self._uow.devices.get_or_raise(payload.device_id, "设备")
        job = await self._uow.jobs.get_or_raise(report.job_id, "任务")
        alert = await self._uow.alerts.add(
            Alert(
                device_id=device.id,
                alert_type=payload.alert_type,
                level=payload.level,
                # 前缀带任务编号，告警台账一眼能回到是哪条任务；截到 512 是因为
                # 报障正文本身就允许写满 512，拼上前缀会溢出 t_alert.content 列宽
                content=f"客户报障（任务 {job.job_no}）：{report.content}"[:512],
                status="open",
                alert_time=datetime.now(),
            )
        )
        report.status = "triaged"
        report.device_id = device.id
        report.handler_id = handler_id
        report.alert_id = alert.id
        report.handle_note = payload.note
        await self._uow.commit()
        return (await self._decorate([report]))[0]

    async def reject(
        self, report_id: int, handler_id: int, payload: AlertReportRejectIn
    ) -> AlertReportOut:
        """驳回报障：不生成告警，只把理由回给客户。

        刻意不建 ``t_alert`` 行 —— 不构成故障的报障进了告警统计，看板上"有多少告警
        没闭环"就不再代表算力健康度了。
        """
        report = await self._uow.alert_reports.get_or_raise(report_id, "报障")
        ensure_report_actionable(report.status)
        report.status = "rejected"
        report.handler_id = handler_id
        report.handle_note = payload.reason
        await self._uow.commit()
        return (await self._decorate([report]))[0]

    async def _decorate(self, items: list[AlertReport]) -> list[AlertReportOut]:
        """整页批量补齐出参里的跨表显示字段（任务编号、用户名、设备编码、告警）。

        报障表只存 id：逐行反查会变成每页 4 x page_size 次往返，这里每种只查一次。
        """
        jobs = await self._uow.jobs.list_by_ids(sorted({item.job_id for item in items}))
        job_nos = {job.id: job.job_no for job in jobs}
        user_ids = sorted(
            {item.customer_id for item in items}
            | {item.handler_id for item in items if item.handler_id is not None}
        )
        users = await self._uow.users.list_by_ids(user_ids)
        names = {user.id: (user.real_name or user.username) for user in users}
        codes = await self._uow.devices.code_map(
            [item.device_id for item in items if item.device_id is not None]
        )
        alerts = await self._uow.alerts.list_by_ids(
            sorted({item.alert_id for item in items if item.alert_id is not None})
        )
        alert_map = {alert.id: alert for alert in alerts}
        return [
            AlertReportOut(
                id=item.id,
                job_id=item.job_id,
                job_no=job_nos.get(item.job_id),
                customer_id=item.customer_id,
                customer_name=names.get(item.customer_id),
                content=item.content,
                status=item.status,
                device_id=item.device_id,
                device_code=codes.get(item.device_id),
                handler_id=item.handler_id,
                handler_name=names.get(item.handler_id),
                handle_note=item.handle_note,
                alert=(
                    to_alert_out(alert_map[item.alert_id], codes.get(item.device_id))
                    if item.alert_id in alert_map
                    else None
                ),
                created_at=item.created_at,
            )
            for item in items
        ]
