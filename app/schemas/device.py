"""设备 Schema。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal, get_args

from pydantic import ConfigDict, Field, field_validator

from app.schemas.common import AppBaseModel, ORMModel

# 枚举取值的唯一来源是下面的 Literal：Pydantic 会在 Create / Update / 查询参数
# 三个入口自动拦截非法值，不需要每个 Schema 再手写一遍白名单校验器。
# 元组由 Literal 反推得出，供文案拼接与 Service 层集合判断复用，两者不会走偏。
# 取值对齐设计文档 4.2：服务器 / GPU 卡 / 存储 / 网络
DeviceType = Literal["server", "gpu", "storage", "network"]
# 取值对齐设计文档 4.2：空闲 / 运行 / 故障 / 维护
DeviceStatus = Literal["idle", "running", "fault", "maintenance"]
# 取值对齐设计文档 4.7：CPU / GPU / 内存 / 温度
MetricType = Literal["cpu", "gpu", "memory", "temp"]

DEVICE_TYPES: tuple[str, ...] = get_args(DeviceType)
DEVICE_STATUSES: tuple[str, ...] = get_args(DeviceStatus)
METRIC_TYPES: tuple[str, ...] = get_args(MetricType)


class DeviceBase(AppBaseModel):
    device_code: str = Field(min_length=2, max_length=64)
    device_type: DeviceType = Field(description=f"类型：{'/'.join(DEVICE_TYPES)}")
    model: str | None = Field(default=None, max_length=128)
    rack_id: str | None = Field(default=None, max_length=32)
    cpu_cores: int = Field(default=0, ge=0, le=1024)
    memory_gb: int = Field(default=0, ge=0, le=65536)
    gpu_model: str | None = Field(default=None, max_length=128)
    status: DeviceStatus = Field(default="idle", description=f"状态：{'/'.join(DEVICE_STATUSES)}")

    @field_validator("device_code")
    @classmethod
    def _upper_code(cls, value: str) -> str:
        """设备编码统一大写：现场贴码常混用大小写，归一化后可避免重复纳管。"""
        return value.upper()


class DeviceCreate(DeviceBase):
    pass


class DeviceUpdate(AppBaseModel):
    """改设备与建设备共用同一套枚举，否则 PATCH 能把设备改成字典外的值。"""

    device_type: DeviceType | None = None
    model: str | None = None
    rack_id: str | None = None
    cpu_cores: int | None = Field(default=None, ge=0, le=1024)
    memory_gb: int | None = Field(default=None, ge=0, le=65536)
    gpu_model: str | None = None
    status: DeviceStatus | None = None


class DeviceOut(ORMModel):
    id: int
    device_code: str
    device_type: str
    model: str | None
    rack_id: str | None
    cpu_cores: int
    memory_gb: int
    gpu_model: str | None
    status: str
    created_at: datetime


class DeviceMetricCreate(AppBaseModel):
    """设备指标上报入参（采集器接口）。

    ``extra="forbid"``：采集器如果把字段名写错（比如 value 代替 metric_value），
    默认行为是静默丢弃、按 0 入库，监控曲线会一直趴在地上且无人报警。
    机器对机器的接口必须让拼写错误当场失败，所以这里拒绝多余字段。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    device_id: int
    metric_type: MetricType
    usage_rate: Decimal = Field(default=Decimal("0"), ge=0, le=100)
    metric_value: Decimal = Field(default=Decimal("0"))
    collect_time: datetime


class DeviceMetricOut(ORMModel):
    id: int
    device_id: int
    metric_type: str
    usage_rate: Decimal
    metric_value: Decimal
    collect_time: datetime
    create_time: datetime | None = None


class DeviceStatusOut(ORMModel):
    """设备实时状态（设计文档 3.2：GET /devices/{id}/status）。

    最新一条指标即"实时"读数；设备从未上报指标时 latest 为 None，
    前端据此显示"暂无采集数据"而不是 404。
    """

    device_id: int
    device_code: str
    status: str
    collect_time: datetime | None = Field(default=None, description="最新采集时间")
    latest: DeviceMetricOut | None = Field(default=None, description="最新一条指标")
    recent: list[DeviceMetricOut] = Field(default_factory=list, description="最近 N 条指标")
    open_alert_count: int = Field(default=0, description="未闭环告警数")
