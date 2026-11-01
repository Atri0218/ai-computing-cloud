"""报障工单接口：客户提交、列表回显、运维分诊转告警、驳回。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    AlertReportServiceDep,
    CurrentUser,
    KeywordDep,
    PaginationDep,
    customer_scope,
    require_permissions,
)
from app.core.response import UnifiedApiRoute
from app.schemas.alert_report import (
    AlertReportCreate,
    AlertReportOut,
    AlertReportRejectIn,
    AlertReportTriageIn,
    ReportStatus,
)
from app.schemas.common import Page

router = APIRouter(
    prefix="/alert-reports",
    tags=["报障分诊"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("alert:report"))],
)
handle_only = Depends(require_permissions("alert:handle"))


@router.get("", response_model=Page[AlertReportOut], summary="报障列表")
async def list_reports(
    pagination: PaginationDep,
    service: AlertReportServiceDep,
    user: CurrentUser,
    job_id: int | None = Query(default=None, description="按任务过滤（任务详情页回显报障状态用）"),
    status: ReportStatus | None = Query(default=None, description="按状态过滤"),
    keyword: KeywordDep = None,
) -> Page[AlertReportOut]:
    """客户身份由 ``customer_scope`` 锁在自己的 customer_id 上，传别人的 ID 也拿不到行。"""
    return await service.list_reports(
        pagination, scope=customer_scope(user), job_id=job_id, status=status, keyword=keyword
    )


@router.post("", response_model=AlertReportOut, status_code=201, summary="提交报障")
async def create_report(
    payload: AlertReportCreate, service: AlertReportServiceDep, user: CurrentUser
) -> AlertReportOut:
    """客户入口是任务详情页的「报障」按钮。

    后台角色也能调这里代客报障：入参只有 job_id + 现象，报障归属仍记任务的主人，
    所以运维在分诊台看到的是"谁的任务出了问题"，不是"谁点了按钮"。
    """
    return await service.create_report(payload, scope=customer_scope(user))


@router.patch(
    "/{report_id}/triage",
    response_model=AlertReportOut,
    summary="分诊转告警",
    dependencies=[handle_only],
)
async def triage_report(
    report_id: int, payload: AlertReportTriageIn, service: AlertReportServiceDep, user: CurrentUser
) -> AlertReportOut:
    """设备、类型、级别由运维认定；处理人取当前登录用户，不让前端伪造。"""
    return await service.triage(report_id, user.id, payload)


@router.patch(
    "/{report_id}/reject",
    response_model=AlertReportOut,
    summary="驳回报障",
    dependencies=[handle_only],
)
async def reject_report(
    report_id: int, payload: AlertReportRejectIn, service: AlertReportServiceDep, user: CurrentUser
) -> AlertReportOut:
    """驳回不生成告警，只把理由回给客户。"""
    return await service.reject(report_id, user.id, payload)
