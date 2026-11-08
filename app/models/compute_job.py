"""算力任务模型 -> t_compute_job。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.resource_pool import ResourcePool


class ComputeJob(Base, TimestampMixin):
    """一次算力任务（训练/推理/数据作业），是调度与计费的事实来源。

    不声明 orders 关系：账单侧按 job_id 批量反查任务即可（见 BillingService.statements），
    ``lazy="selectin"`` 会让每次任务列表/详情都额外捞一遍订单表。
    """

    __tablename__ = "t_compute_job"
    __table_args__ = (
        Index("idx_job_pool_status", "pool_id", "status"),
        Index("idx_job_customer", "customer_id"),
        Index("idx_job_priority_status", "priority", "status"),
        {"comment": "算力任务表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, comment="任务编号")
    pool_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_resource_pool.id", ondelete="RESTRICT"),
        nullable=False,
        comment="资源池 ID",
    )
    job_type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="类型: training 训练/inference 推理/data 数据作业"
    )
    customer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("t_user.id", ondelete="RESTRICT"), nullable=False, comment="客户 ID"
    )
    gpu_num: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="申请 GPU 数")
    cpu_num: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="申请 CPU 核数"
    )
    priority: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=1, comment="优先级: 1 低/2 中/3 高（越大越先调度）"
    )
    # 运行时长上限（分钟）：内置调度器据此在 start_time + 该时长到期时自动结单。
    # 存分钟而不是存到期时刻，是为了让"重启后还要等多久"能从 start_time 复算，
    # 不依赖进程内存里的定时器状态。
    # 这里的 60 是兜底（正常路径由 Service 显式赋值，口径见 config 的
    # job_default_time_limit_minutes）；tests/test_scheduler.py 会钉住两处取值一致。
    time_limit_minutes: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=60,
        server_default="60",
        comment="运行时长上限（分钟），到期自动置 succeeded 并释放算力",
    )
    start_time: Mapped[datetime | None] = mapped_column(DateTime, comment="开始时间")
    end_time: Mapped[datetime | None] = mapped_column(DateTime, comment="结束时间")
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="queued",
        comment="状态: queued 排队/running 运行/succeeded 完成/failed 失败/canceled 取消",
    )
    queue_hold: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="0",
        comment="是否暂停调度；true 时保持 queued 且调度器必须跳过",
    )
    queue_hold_reason: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="暂停调度原因"
    )
    queued_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "t_user.id",
            name="fk_compute_job_queued_by_user",
            ondelete="SET NULL",
        ),
        nullable=True,
        comment="执行暂停排队的用户 ID",
    )
    queued_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="最近一次暂停排队时间"
    )
    accumulated_run_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="暂停前累计已运行秒数",
    )

    # 队列视图要展示资源池名（app/services/compute_job.py 读 job.pool.pool_name），
    # 这是本模型唯一有真实读取方的关系，所以只在这里声明、只保留 selectin 预加载；
    # 反向的 ResourcePool.jobs 已删除，双向各挂 selectin 会让资源池列表把任务表整表捞进内存。
    pool: Mapped[ResourcePool] = relationship("ResourcePool", lazy="selectin")

    def expires_at(self) -> datetime | None:
        """自动结单时刻 = 开始时间 + 时长上限；尚未起调的行没有到期时刻。

        从 start_time 起算而不是从提交起算，和计费口径保持一致：
        ``BillingService._job_hours`` 用的是 start_time~end_time，排队时间不计费。
        """
        if self.start_time is None:
            return None
        return self.start_time + timedelta(minutes=self.time_limit_minutes)
