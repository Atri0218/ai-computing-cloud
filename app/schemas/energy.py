"""能效 Schema。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import Field, ValidationInfo, field_validator, model_validator

from app.schemas.common import AppBaseModel, ORMModel


class EnergyMetricBase(AppBaseModel):
    record_date: date
    it_energy: Decimal = Field(default=Decimal("0"), ge=0, description="IT 能耗 kWh")
    cooling_energy: Decimal = Field(default=Decimal("0"), ge=0, description="制冷能耗 kWh")
    total_energy: Decimal = Field(default=Decimal("0"), ge=0, description="总能耗 kWh")
    pue: Decimal | None = Field(
        default=None, ge=1, le=5, description="PUE，缺省时由 总能耗 / IT 能耗 推算"
    )
    carbon_emission: Decimal = Field(default=Decimal("0"), ge=0, description="碳排放 kgCO2e")

    @field_validator("total_energy")
    @classmethod
    def _check_total(cls, value: Decimal, info: ValidationInfo) -> Decimal:
        """业务规则：总能耗不得小于 IT 能耗（否则 PUE < 1，物理上不可能）。"""
        it_energy = info.data.get("it_energy", Decimal("0"))
        if value < it_energy:
            raise ValueError("总能耗不能小于 IT 能耗")
        return value


class EnergyMetricCreate(EnergyMetricBase):
    """能效数据上报入参（设计文档 3.2：POST /energy/report，内部采集接口）。

    PUE 与碳排放允许不传，由 Service 层按口径推导（Schema 不读全局配置，
    保持"校验层无副作用"的分层约定）。
    """

    @model_validator(mode="after")
    def _check_partial_energy(self) -> EnergyMetricCreate:
        """允许只报 IT 能耗 + 总能耗，由服务端算 PUE；二者全空则无意义。"""
        if not self.it_energy and not self.total_energy:
            raise ValueError("it_energy 与 total_energy 至少填一项")
        return self


class EnergyMetricOut(ORMModel):
    id: int
    record_date: date
    it_energy: Decimal
    cooling_energy: Decimal
    total_energy: Decimal
    pue: Decimal
    carbon_emission: Decimal
    create_time: datetime


class PueTrendPoint(ORMModel):
    """PUE 趋势点。"""

    record_date: date
    pue: Decimal
    total_energy: Decimal


class PueSnapshot(ORMModel):
    """单日 PUE 指标（设计文档 3.3.2）。

    文档示例里 unit 出现了两次（kWh 与 kgCO2），JSON 同名键会互相覆盖，
    这里拆成 energy_unit / carbon_unit 两个字段，语义不丢且合法。
    """

    date: date
    pue: Decimal
    it_energy: Decimal
    total_energy: Decimal
    cooling_energy: Decimal
    carbon_emission: Decimal
    energy_unit: str = Field(default="kWh", description="能耗单位")
    carbon_unit: str = Field(default="kgCO2", description="碳排单位")
    trend: str = Field(default="", description="近 N 日 PUE 趋势描述")


class CarbonSummary(ORMModel):
    """碳排核算汇总。"""

    year: int
    total_carbon: Decimal = Field(description="年度累计碳排 kgCO2e")
    avg_pue: Decimal = Field(description="平均 PUE")
    total_energy: Decimal = Field(description="年度累计能耗 kWh")
