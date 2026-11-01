"""告警服务。"""

from __future__ import annotations

from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import ConflictError
from app.models.alert import Alert
from app.schemas.alert import AlertCreate, AlertHandleIn, AlertOut, AlertStats
from app.schemas.common import Page


def ensure_alert_closable(current: str, target: str) -> None:
    """告警状态机：``open`` 只能闭环成 ``resolved``，反向与重复处理都拒绝。

    处理动作会写下 ``handler_id``，它是"谁在什么时候处理了这条告警"的留痕；
    允许 resolved 退回 open 等于把留痕擦掉，也让告警统计的未闭环数失去意义。
    同一现象再次发生应当由采集器上报一条新告警，而不是重开旧记录。
    """
    if current != "open":
        raise ConflictError(f"告警已闭环({current})，不能重复处理或回退为未处理")
    if target != "resolved":
        raise ConflictError(f"告警处理只能置为 resolved，收到 {target}")


def to_alert_out(alert: Alert, device_code: str | None) -> AlertOut:
    """实体 -> 出参。``device_code`` 不在 t_alert 上，由调用方按批查结果传进来。

    报障分诊台（``AlertReportService``）要把生成的告警整条嵌进工单出参，
    所以这个转换是模块级函数而不是 ``AlertService`` 的私有方法：两处共用一份口径，
    免得告警加了列之后只改了一边、两个页面对同一条告警说出不同的话。
    """
    return AlertOut(
        id=alert.id,
        device_id=alert.device_id,
        device_code=device_code,
        alert_type=alert.alert_type,
        level=alert.level,
        content=alert.content,
        status=alert.status,
        handler_id=alert.handler_id,
        alert_time=alert.alert_time,
    )


class AlertService:
    """告警业务：上报、分页、处理闭环。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def list_alerts(
        self,
        pagination: PaginationParams,
        *,
        device_id: int | None = None,
        level: str | None = None,
        status: str | None = None,
        keyword: str | None = None,
    ) -> Page[AlertOut]:
        items, total = await self._uow.alerts.paginate(
            filters={"device_id": device_id, "level": level, "status": status},
            keyword=keyword,
            offset=pagination.offset,
            limit=pagination.limit,
            order_by="-alert_time",
        )
        # 编码在 t_device 上：整页一次 IN 查询补齐，运营手里拿的是编码而不是内部 id
        codes = await self._uow.devices.code_map([item.device_id for item in items])
        return Page(
            items=[to_alert_out(item, codes.get(item.device_id)) for item in items],
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    async def create_alert(self, payload: AlertCreate) -> AlertOut:
        """告警上报（采集器/巡检任务调用）。"""
        device = await self._uow.devices.get_or_raise(payload.device_id, "设备")
        alert = await self._uow.alerts.add(Alert(**payload.model_dump()))
        await self._uow.commit()
        return to_alert_out(alert, device.device_code)

    async def handle(self, alert_id: int, handler_id: int, payload: AlertHandleIn) -> AlertOut:
        """告警处理：记录处理人并沿 open → resolved 闭环。"""
        alert = await self._uow.alerts.get_or_raise(alert_id, "告警")
        ensure_alert_closable(alert.status, payload.status)
        alert.status = payload.status
        alert.handler_id = handler_id
        await self._uow.commit()
        codes = await self._uow.devices.code_map([alert.device_id])
        return to_alert_out(alert, codes.get(alert.device_id))

    async def stats(self) -> AlertStats:
        """告警统计：未闭环数量 + 级别分布。"""
        return AlertStats(
            open_count=await self._uow.alerts.count_open(),
            by_level=await self._uow.alerts.count_by_level(),
        )
