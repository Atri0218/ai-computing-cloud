"""绿色能效接口：PUE 监控、能耗对比、碳排核算。"""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query

from app.api.deps import EnergyServiceDep, require_permissions
from app.core.response import UnifiedApiRoute
from app.schemas.energy import (
    CarbonSummary,
    EnergyMetricCreate,
    EnergyMetricOut,
    PueSnapshot,
    PueTrendPoint,
)

router = APIRouter(
    prefix="/energy",
    tags=["绿色能效"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("energy:view"))],
)
manage_only = Depends(require_permissions("energy:manage"))


@router.post(
    "/report",
    response_model=EnergyMetricOut,
    status_code=201,
    summary="上报能效指标（内部采集接口）",
    dependencies=[manage_only],
)
async def report(payload: EnergyMetricCreate, service: EnergyServiceDep) -> EnergyMetricOut:
    """设计文档 3.2：POST /api/v1/energy/report。

    这是动环/采集侧的内部接口，按 record_date 幂等覆盖当天读数，
    采集器重发同一天的数据不会产生重复行。
    """
    return await service.report(payload)


@router.get("/pue", response_model=PueSnapshot, summary="单日 PUE 指标")
async def pue(
    service: EnergyServiceDep,
    target_date: date = Query(default_factory=date.today, alias="date", description="查询日期"),
    trend_days: int = Query(default=30, ge=1, le=365, description="趋势回溯天数"),
) -> PueSnapshot:
    """设计文档 3.2 + 3.3.2：GET /api/v1/energy/pue?date=YYYY-MM-DD。"""
    return await service.pue_snapshot(target_date, trend_days=trend_days)


@router.get("/metrics", response_model=list[EnergyMetricOut], summary="能耗对比（区间查询）")
async def list_metrics(
    service: EnergyServiceDep,
    start: date = Query(default_factory=lambda: date.today() - timedelta(days=30)),
    end: date = Query(default_factory=date.today),
) -> list[EnergyMetricOut]:
    if start > end:
        return []
    return await service.list_metrics(start, end)


@router.get("/pue-trend", response_model=list[PueTrendPoint], summary="PUE 趋势")
async def pue_trend(
    service: EnergyServiceDep,
    days: int = Query(default=30, ge=1, le=365, description="最近 N 天"),
) -> list[PueTrendPoint]:
    return await service.pue_trend(days)


@router.get("/carbon", response_model=CarbonSummary, summary="碳排核算")
async def carbon_summary(
    service: EnergyServiceDep,
    year: int | None = Query(default=None, ge=2000, le=2100, description="年度，默认今年"),
) -> CarbonSummary:
    return await service.carbon_summary(year)
