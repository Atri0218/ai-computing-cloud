"""客户报障工单模型 -> t_alert_report。

这张表是「人发现的异常」进入告警体系的唯一入口：
客户在任务详情里报障，运维分诊时认定设备、类型和级别，单向生成一条 t_alert。

方向是单程的：报障不会被告警反向创建，也不计入告警的未闭环数（open_count 只数
``t_alert.status='open'``）。未分诊的报障对运营来说是「待办」，不是「故障」，
混进同一个计数会让看板上的告警数失去"有多严重"的含义。
"""

from __future__ import annotations

from sqlalchemy import BigInteger, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class AlertReport(Base, TimestampMixin):
    """一条客户报障，及其分诊结果。

    类型与级别刻意不放在这张表上：那是运维的判断，不是客户的描述。
    分诊后它们只存在于生成的 ``t_alert`` 行里（由 ``alert_id`` 指过去），
    这里若再存一份，两边改一处就分叉。

    不声明关系：出参需要的任务编号、设备编码、告警摘要都由服务层按整页 id 批查补齐，
    和 ``Alert`` 一个口径 —— ``lazy="selectin"`` 会把不读这些列的统计查询也拖上跨表 JOIN。
    """

    __tablename__ = "t_alert_report"
    __table_args__ = (
        Index("idx_report_customer", "customer_id"),
        Index("idx_report_job", "job_id"),
        # 分诊台按状态取待办，pending 永远是少数，这个组合能覆盖列表默认视图
        Index("idx_report_status_created", "status", "created_at"),
        {"comment": "客户报障工单表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_compute_job.id", ondelete="RESTRICT"),
        nullable=False,
        comment="报障针对的任务 ID",
    )
    # 归属客户由任务派生，不来自请求体：后台角色代客报障时记的也是真实客户，
    # 而且客户拿别人的 job_id 提交会在归属校验处直接被拒（见 AlertReportService）。
    customer_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_user.id", ondelete="RESTRICT"),
        nullable=False,
        comment="报障客户 ID",
    )
    content: Mapped[str] = mapped_column(
        String(512), nullable=False, comment="报障内容（客户描述的现象，不含类型/级别判断）"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        comment="状态: pending 待分诊/triaged 已转告警/rejected 已驳回",
    )
    device_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("t_device.id", ondelete="SET NULL"), comment="分诊认定的设备 ID"
    )
    handler_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("t_user.id", ondelete="SET NULL"), comment="分诊人 ID"
    )
    alert_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("t_alert.id", ondelete="SET NULL"),
        comment="分诊生成的告警 ID（单向，pending/rejected 时为 NULL）",
    )
    handle_note: Mapped[str | None] = mapped_column(
        String(255), comment="分诊说明 / 驳回理由（回给客户看）"
    )
