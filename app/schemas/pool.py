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
    """配额分配入参：给某客户在某池中预留算力。"""

    pool_id: int
    customer_id: int
    gpu_num: int = Field(default=0, ge=0, le=10_000)
    cpu_num: int = Field(default=0, ge=0, le=100_000)

    @model_validator(mode="after")
    def _check_resource(self) -> QuotaAllocateIn:
        """0/0 分配必须拦下：它会一路走到 commit 并返回 200，前端弹"分配成功"，
        而池的 used_gpu/used_cpu 一个都没动。口径与 ComputeJobBase 的同名规则一致。
        """
        if self.gpu_num == 0 and self.cpu_num == 0:
            raise ValueError("GPU 与 CPU 分配量不能同时为 0（至少分配一项）")
        return self


class UtilizationPoint(ORMModel):
    """利用率监控数据点。"""

    pool_id: int
    pool_name: str
    gpu_usage_rate: float
    cpu_usage_rate: float
