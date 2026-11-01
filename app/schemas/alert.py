"""告警 Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, get_args

from pydantic import Field

from app.schemas.common import AppBaseModel, ORMModel

# 枚举以 Literal 为唯一来源：告警级别/状态/类型三处（上报、处理、列表筛选）共用同一份字典
# 取值对齐设计文档 4.8：1 提示 / 2 一般 / 3 严重
AlertLevel = Literal["info", "warning", "critical"]
# 取值对齐设计文档 4.8：0 未处理 / 1 已处理
AlertStatus = Literal["open", "resolved"]
# 取值对齐设计文档 4.8：过温 / 高负载 / 宕机 / 网络异常
AlertType = Literal["temp", "load", "offline", "network"]

ALERT_LEVELS: tuple[str, ...] = get_args(AlertLevel)
ALERT_STATUSES: tuple[str, ...] = get_args(AlertStatus)
ALERT_TYPES: tuple[str, ...] = get_args(AlertType)


class AlertBase(AppBaseModel):
    device_id: int
    alert_type: AlertType = Field(description=f"告警类型：{'/'.join(ALERT_TYPES)}")
    level: AlertLevel = Field(default="warning", description=f"级别：{'/'.join(ALERT_LEVELS)}")
    content: str = Field(min_length=2, max_length=512)
    alert_time: datetime = Field(description="告警发生时间")


class AlertCreate(AlertBase):
    pass


class AlertHandleIn(AppBaseModel):
    """告警处理入参。

    没有 remark 字段：t_alert（设计文档 4.8）没有备注列，收下又丢弃等于骗调用方。
    """

    status: AlertStatus = Field(description=f"目标状态：{'/'.join(ALERT_STATUSES)}")


class AlertOut(ORMModel):
    id: int
    device_id: int
    device_code: str | None = Field(
        default=None, description="设备编码：t_alert 只存 device_id，列表按它跨到 t_device 补出"
    )
    alert_type: str
    level: str
    content: str
    status: str
    handler_id: int | None
    alert_time: datetime


class AlertStats(ORMModel):
    """告警统计（看板/告警页头部）。"""

    open_count: int = Field(description="未闭环告警数")
    by_level: dict[str, int] = Field(default_factory=dict, description="按级别分布")
