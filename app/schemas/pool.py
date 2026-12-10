"""资源池 Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, get_args

from pydantic import Field, model_validator

from app.schemas.common import AppBaseModel, ORMModel

# 枚举以 Literal 为唯一来源，Create / Update / 查询参数三处自动校验
# 取值对齐设计文档 4.3：GPU 池 / CPU 池 / 混合池
PoolType = Literal["gpu", "cpu", "hybrid"]
# 取值对齐设计文档 4.3：0 启用 / 1 停用
PoolStatus = Literal["active", "disabled"]

POOL_TYPES: tuple[str, ...] = get_args(PoolType)
POOL_STATUSES: tuple[str, ...] = get_args(PoolStatus)

# 类型与总量的绑定：GPU 池只卖 GPU，CPU 池只卖 CPU，两种都卖才是混合池。
# 口径来自设计文档 4.3，页面锁输入框、接口层也拦，两边同一份规则。
_LOCKED_DIMENSION = {
    "gpu": ("GPU", "total_cpu", "CPU"),
    "cpu": ("CPU", "total_gpu", "GPU"),
}


def type_total_violation(pool_type: str, total_gpu: int, total_cpu: int) -> str | None:
    """返回 None 表示自洽；否则给出可以直接给操作者看的文案。

    写成函数而不是 validator，是因为改池要校验"合并后的结果"：PATCH 只带一两个字段，
    单看请求体判不出矛盾，得把当前行的总量叠上去再判。
    """
    locked = _LOCKED_DIMENSION.get(pool_type)
    if locked is None:
        return None
    type_label, field, dim_label = locked
    if {"total_gpu": total_gpu, "total_cpu": total_cpu}[field]:
        return f"{type_label} 池不能设置 {dim_label} 总量，要同时提供两种算力请把类型改为混合池"
    return None


class ResourcePoolBase(AppBaseModel):
    pool_code: str = Field(min_length=2, max_length=64)
    pool_name: str = Field(min_length=2, max_length=128)
    pool_type: PoolType = Field(description=f"类型：{'/'.join(POOL_TYPES)}")
    total_gpu: int = Field(default=0, ge=0, le=100_000)
    total_cpu: int = Field(default=0, ge=0, le=1_000_000)
    status: PoolStatus = Field(default="active", description=f"状态：{'/'.join(POOL_STATUSES)}")

    @model_validator(mode="after")
    def _check_type_totals(self) -> ResourcePoolBase:
        """与 QuotaAllocateIn._check_resource 同一套做法：模型层拦下，走 422/10002，
        不让"GPU 池挂着 1024 CPU 总量"这种自相矛盾的行进库。
        """
        violation = type_total_violation(self.pool_type, self.total_gpu, self.total_cpu)
        if violation:
            raise ValueError(violation)
        return self


class ResourcePoolCreate(ResourcePoolBase):
    pass


class ResourcePoolUpdate(AppBaseModel):
    """改池与建池同一套枚举与量纲上限：否则 PATCH 是绕过 Create 约束的后门。"""

    pool_name: str | None = Field(default=None, min_length=2, max_length=128)
    pool_type: PoolType | None = None
    total_gpu: int | None = Field(default=None, ge=0, le=100_000)
    total_cpu: int | None = Field(default=None, ge=0, le=1_000_000)
    status: PoolStatus | None = None


class ResourcePoolOut(ORMModel):
    id: int
    pool_code: str
    pool_name: str
    pool_type: str
    total_gpu: int
    used_gpu: int
    total_cpu: int
    used_cpu: int
    status: str
    created_at: datetime
    # 计算字段（非数据库列），由 Service 填充
    gpu_usage_rate: float = Field(default=0.0, description="GPU 利用率 %")
    cpu_usage_rate: float = Field(default=0.0, description="CPU 利用率 %")


class QuotaAllocateIn(AppBaseModel):
    """配额分配入参：给某客户在某池里设一条算力上限。

    注意这里给的是**上限**（limit），不是"从池子里扣走多少"：
    池的 used_gpu/used_cpu 只由任务驱动，分配动作本身不再改池子余量。
    """

    pool_id: int
    customer_id: int
    gpu_limit: int = Field(default=0, ge=0, le=10_000, description="GPU 上限（卡）")
    cpu_limit: int = Field(default=0, ge=0, le=100_000, description="CPU 上限（核）")
    note: str | None = Field(default=None, max_length=255, description="备注")

    @model_validator(mode="after")
    def _check_resource(self) -> QuotaAllocateIn:
        """0/0 必须拦下：一条什么都不允许的配额不是"分配"，只会让人误以为配好了。
        真要停掉某客户的额度，应该用调整接口显式设 0 并留备注。
        口径与 ComputeJobBase 的同名规则一致。
        """
        if self.gpu_limit == 0 and self.cpu_limit == 0:
            raise ValueError("GPU 与 CPU 上限不能同时为 0（至少分配一项）")
        return self


class QuotaUpdateIn(AppBaseModel):
    """配额调整入参：PATCH 语义，只改传上来的字段。

    下限不在这里拦（schema 判不出"当前已用多少"），
    由 Service 叠加当前占用后再校验，见 ResourcePoolService.update_quota。
    """

    gpu_limit: int | None = Field(default=None, ge=0, le=10_000)
    cpu_limit: int | None = Field(default=None, ge=0, le=100_000)
    note: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def _check_not_empty(self) -> QuotaUpdateIn:
        """一个字段都没传的 PATCH 要拒绝：否则返回 200，页面刷新后什么都没变。"""
        if not self.model_fields_set:
            raise ValueError("至少提供一个要修改的字段")
        return self


class QuotaOut(ORMModel):
    """配额出参：上限、已用、剩余三件套一起给，页面不用自己算。

    已用量与剩余量是 Service 用任务表实时聚合出来的计算字段，不是数据库列。
    """

    id: int
    pool_id: int
    pool_name: str
    customer_id: int
    customer_name: str
    gpu_limit: int
    cpu_limit: int
    gpu_used: int
    cpu_used: int
    gpu_available: int
    cpu_available: int
    note: str | None = None
    created_at: datetime
    updated_at: datetime


class UtilizationPoint(ORMModel):
    """利用率监控数据点。"""

    pool_id: int
    pool_name: str
    gpu_usage_rate: float
    cpu_usage_rate: float
