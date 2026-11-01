"""报障工单 Schema。

入参里没有 alert_type / level / device_id：客户描述的是"我看到什么现象"，
类型、级别和归因设备是运维分诊那一刻的判断，两边字段不重合是这张表的核心口径。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, get_args

from pydantic import Field

from app.schemas.alert import AlertLevel, AlertOut, AlertType
from app.schemas.common import AppBaseModel, ORMModel

# 报障自己的状态机（不等于 t_alert 的 open/resolved）：
# pending 待分诊 -> triaged 已转告警 / rejected 已驳回，终态不可回退
ReportStatus = Literal["pending", "triaged", "rejected"]


class AlertReportCreate(AppBaseModel):
    """客户（或后台代客）提交报障。"""

    job_id: int = Field(description="报障针对的任务 ID")
    content: str = Field(
        min_length=2, max_length=512, description="客户描述的现象，例如「loss 不再下降」"
    )


class AlertReportTriageIn(AppBaseModel):
    """运维分诊成告警：设备、类型、级别三件事由运维认定。"""

    device_id: int = Field(description="认定设备 ID")
    alert_type: AlertType = Field(description=f"告警类型：{'/'.join(get_args(AlertType))}")
    level: AlertLevel = Field(
        default="warning", description=f"级别：{'/'.join(get_args(AlertLevel))}"
    )
    note: str | None = Field(default=None, max_length=255, description="分诊说明，回给客户看")


class AlertReportRejectIn(AppBaseModel):
    """运维驳回报障：必须给理由，否则客户只看到"没人理"。"""

    reason: str = Field(min_length=2, max_length=255, description="驳回理由，回给客户看")


class AlertReportOut(ORMModel):
    """报障出参。

    不暴露 ``updated_at``：和 ``WalletOut`` 同一个理由 —— 那一列由 ``TimestampMixin``
    的 server-side ``onupdate`` 生成，UPDATE 之后被标记为过期，提交后再读就是
    MissingGreenlet。分诊时刻由 ``alert.alert_time`` 给出（两者同一条事务，取值相同）。
    """

    id: int
    job_id: int
    job_no: str | None = Field(
        default=None, description="任务编号：列表按它跨到 t_compute_job 补出"
    )
    customer_id: int
    customer_name: str | None = Field(default=None, description="报障客户显示名")
    content: str
    status: str
    device_id: int | None
    device_code: str | None = Field(default=None, description="分诊认定设备的编码")
    handler_id: int | None
    handler_name: str | None = Field(default=None, description="分诊人显示名")
    handle_note: str | None = Field(default=None, description="分诊说明 / 驳回理由")
    alert: AlertOut | None = Field(
        default=None,
        description="分诊生成的告警（含类型/级别/处理状态）；pending 与 rejected 为 null",
    )
    created_at: datetime
