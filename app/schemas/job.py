"""算力任务 Schema。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal, get_args

from pydantic import Field, model_validator

from app.core.config import get_settings
from app.schemas.common import AppBaseModel, ORMModel

# 枚举以 Literal 为唯一来源；终态/可取消状态是它的子集，仍是普通元组
# 取值对齐设计文档 4.4：训练 / 推理 / 数据作业
JobType = Literal["training", "inference", "data"]
# 取值对齐设计文档 4.4：0 排队 / 1 运行 / 2 完成 / 3 失败 / 4 取消
JobStatus = Literal["queued", "running", "succeeded", "failed", "canceled"]

JOB_TYPES: tuple[str, ...] = get_args(JobType)
JOB_STATUSES: tuple[str, ...] = get_args(JobStatus)
# 可主动取消的状态：运行中或排队中
CANCELABLE_STATUSES = ("queued", "running")
# 已完成/失败/取消：终态，不可再流转
FINAL_STATUSES = ("succeeded", "failed", "canceled")
# 取值对齐设计文档 4.4：1 低 / 2 中 / 3 高（数值越大越优先）
PRIORITY_LOW = 1
PRIORITY_MID = 2
PRIORITY_HIGH = 3


class ComputeJobBase(AppBaseModel):
    pool_id: int | None = Field(
        default=None, description="目标资源池；不传则由调度侧自动挑选满足余量的池"
    )
    job_type: JobType = Field(description=f"类型：{'/'.join(JOB_TYPES)}")
    customer_id: int
    gpu_num: int = Field(default=0, ge=0, le=10_000)
    cpu_num: int = Field(default=0, ge=0, le=100_000)
    priority: int = Field(
        default=PRIORITY_LOW, ge=1, le=3, description="优先级：1 低 / 2 中 / 3 高"
    )

    @model_validator(mode="after")
    def _check_resource(self) -> ComputeJobBase:
        """跨字段校验：单字段 validator 无法表达“二者不能同时为 0”。"""
        if self.gpu_num == 0 and self.cpu_num == 0:
            raise ValueError("GPU 与 CPU 申请量不能同时为 0（至少申请一项）")
        return self


class JobSubmitIn(ComputeJobBase):
    """任务提交入参（job_no 由服务端生成，避免客户端伪造编号冲突）。

    framework 对应设计文档 3.3.1 的请求示例：它不参与排程与计费，所以不落库。
    time_limit_minutes 是本地新增列（设计文档 4.4 没有时长上限字段）——
    "到期自动结单"必须有一个能跨进程重启复算的口径，只靠内存定时器做不到。
    """

    framework: str | None = Field(default=None, max_length=64, description="框架，如 PyTorch")
    estimated_hours: int = Field(
        default=0, ge=0, le=8760, description="预估运行时长（小时），用于计算预估费用"
    )
    time_limit_minutes: int = Field(
        default=0,
        ge=0,
        le=525_600,
        description="运行时长上限（分钟），到期由调度器自动结单并释放算力；"
        "0 表示按预估时长折算，预估也为 0 时取默认值",
    )

    @model_validator(mode="after")
    def _resolve_time_limit(self) -> JobSubmitIn:
        """把"时长上限"的三种写法归一成一个正数分钟值。

        优先级：显式分钟 > 预估小时×60 > 配置默认。
        放在 validator 里而不是 Service 里，是因为 out 模型与费用计算都要读同一个值，
        两处各自兜底迟早算出两个不同的时长。
        """
        if self.time_limit_minutes <= 0:
            fallback = get_settings().job_default_time_limit_minutes
            self.time_limit_minutes = self.estimated_hours * 60 or fallback
        return self


class JobStatusUpdate(AppBaseModel):
    status: JobStatus = Field(description=f"目标状态：{'/'.join(JOB_STATUSES)}")


class JobHoldIn(AppBaseModel):
    reason: str = Field(
        min_length=2,
        max_length=255,
        description="暂停调度原因；恢复前该任务不会被调度器自动起调",
    )


class JobMigrateIn(AppBaseModel):
    target_pool_id: int = Field(ge=1, description="目标资源池 ID，必须存在且有余量")


class ComputeJobOut(ORMModel):
    id: int
    job_no: str
    pool_id: int
    job_type: str
    customer_id: int
    gpu_num: int
    cpu_num: int
    priority: int
    time_limit_minutes: int
    start_time: datetime | None
    end_time: datetime | None
    status: str
    queue_hold: bool = False
    queue_hold_reason: str | None = None
    queued_by: int | None = None
    queued_at: datetime | None = None
    accumulated_run_seconds: int = 0
    created_at: datetime


class JobSubmitOut(ORMModel):
    """提交结果：在设计文档 3.3.1 的响应字段基础上给出本单的资金口径。"""

    id: int
    job_no: str
    pool_id: int
    status: str
    start_time: datetime | None
    gpu_num: int
    cpu_num: int
    framework: str | None = None
    estimated_hours: int = 0
    time_limit_minutes: int = Field(default=0, description="运行时长上限（分钟），到期自动结单")
    expected_end_time: datetime | None = Field(
        default=None, description="预计自动结单时刻（未起调时为空）"
    )
    order_no: str = Field(description="本次提交自动生成并已支付的订单号")
    paid_amount: Decimal = Field(description="本单从余额扣掉的金额（元）")
    balance_after: Decimal = Field(description="扣款后的钱包余额（元）")
    unit: str = Field(default="元", description="金额单位")


class JobSweepReport(AppBaseModel):
    """一轮扫描的结果：给 ``POST /jobs/scheduler/run`` 与后台循环的日志用。"""

    finished: int = Field(description="到期自动结单（running -> succeeded）的任务数")
    started: int = Field(description="排队自动起调（queued -> running）的任务数")


class JobQueueItem(ORMModel):
    """队列视图条目：带上资源池名称，避免前端二次请求。"""

    id: int
    job_no: str
    pool_name: str
    job_type: str
    priority: int
    gpu_num: int
    cpu_num: int
    status: str
    queue_hold: bool = False
    queue_hold_reason: str | None = None
    queued_by: int | None = None
    queued_at: datetime | None = None
    accumulated_run_seconds: int = 0
    time_limit_minutes: int = Field(default=0, description="运行时长上限（分钟）")
    wait_seconds: int = Field(default=0, description="自提交起已等待秒数，排队中才有意义")
    run_seconds: int | None = Field(
        default=None, description="已运行秒数（自 start_time 起算）；未起调为 None"
    )
    remain_seconds: int | None = Field(
        default=None, description="距自动结单剩余秒数；排队中为 None"
    )
