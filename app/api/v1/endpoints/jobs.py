"""算力任务接口：提交、队列视图、调度详情、取消。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.api.deps import (
    CurrentUser,
    JobServiceDep,
    KeywordDep,
    PaginationDep,
    assert_owner,
    customer_scope,
    require_permissions,
)
from app.core.response import UnifiedApiRoute
from app.schemas.common import Page
from app.schemas.job import (
    ComputeJobOut,
    JobHoldIn,
    JobMigrateIn,
    JobQueueItem,
    JobStatus,
    JobStatusUpdate,
    JobSubmitIn,
    JobSubmitOut,
    JobSweepReport,
)

router = APIRouter(
    prefix="/jobs",
    tags=["任务调度"],
    route_class=UnifiedApiRoute,
    dependencies=[Depends(require_permissions("job:view"))],
)
submit_only = Depends(require_permissions("job:submit"))
# 状态流转是调度器/运维动作：客户能提交、能取消自己的任务，但不能把任务改成
# succeeded/failed 来伪造结算口径，所以这里单独一个 job:manage 码而不是复用 job:view。
manage_only = Depends(require_permissions("job:manage"))


@router.get("/queue", response_model=list[JobQueueItem], summary="调度队列")
async def job_queue(
    service: JobServiceDep,
    user: CurrentUser,
    pool_id: int | None = Query(default=None, description="按资源池过滤"),
    keyword: KeywordDep = None,
) -> list[JobQueueItem]:
    """注意：/queue 必须声明在 /{job_id} 之前，否则会被路径参数吞掉。"""
    return await service.queue(pool_id=pool_id, customer_id=customer_scope(user), keyword=keyword)


@router.get("", response_model=Page[ComputeJobOut], summary="任务列表")
async def list_jobs(
    pagination: PaginationDep,
    service: JobServiceDep,
    user: CurrentUser,
    pool_id: int | None = Query(default=None),
    customer_id: int | None = Query(default=None),
    status: JobStatus | None = Query(default=None, description="按状态过滤"),
    keyword: KeywordDep = None,
) -> Page[ComputeJobOut]:
    return await service.list_jobs(
        pagination,
        pool_id=pool_id,
        customer_id=customer_scope(user) or customer_id,
        status=status,
        keyword=keyword,
    )


@router.post(
    "",
    response_model=JobSubmitOut,
    status_code=201,
    summary="提交任务",
    dependencies=[submit_only],
)
async def submit_job(
    payload: JobSubmitIn, service: JobServiceDep, user: CurrentUser
) -> JobSubmitOut:
    """设计文档 3.3.1：返回分配到的资源池与预估费用，而不是任务全量字段。

    写入侧同样要锁归属：入参里的 customer_id 是客户端给的，不覆盖的话，
    客户可以把自己的任务记到别人账上（消耗别人的配额与费用）。
    """
    scope = customer_scope(user)
    if scope is not None:
        payload.customer_id = scope
    return await service.submit(payload)


@router.post(
    "/scheduler/run",
    response_model=JobSweepReport,
    summary="立即跑一轮调度",
    dependencies=[manage_only],
)
async def run_scheduler(service: JobServiceDep) -> JobSweepReport:
    """手动触发一轮"到期结单 + 排队起调"，返回处理条数。

    后台循环本来就会做这件事（``AUTO_SCHEDULE=true``），这个入口是给运维和演示用的：
    不想等下一个 tick、或者怀疑循环没起来时点一下，看计数即可判断。
    放在 ``/{job_id}`` 之前声明，纯粹为了读起来跟路径深度一致，两者不会互相匹配。
    """
    return await service.sweep()


@router.get("/{job_id}", response_model=ComputeJobOut, summary="任务详情")
async def get_job(job_id: int, service: JobServiceDep, user: CurrentUser) -> ComputeJobOut:
    job = await service.get_job(job_id)
    assert_owner(customer_scope(user), job.customer_id, "任务")
    return job


@router.patch(
    "/{job_id}/status",
    response_model=ComputeJobOut,
    summary="调度状态流转",
    dependencies=[manage_only],
)
async def update_status(
    job_id: int, payload: JobStatusUpdate, service: JobServiceDep
) -> ComputeJobOut:
    return await service.update_status(job_id, payload)


@router.post(
    "/{job_id}/hold",
    response_model=ComputeJobOut,
    summary="暂停调度并保留排队",
    dependencies=[manage_only],
)
async def hold_job(
    job_id: int,
    payload: JobHoldIn,
    service: JobServiceDep,
    user: CurrentUser,
) -> ComputeJobOut:
    return await service.hold(job_id, payload, user_id=user.id)


@router.post(
    "/{job_id}/resume",
    response_model=ComputeJobOut,
    summary="恢复暂停的排队任务",
    dependencies=[manage_only],
)
async def resume_job(job_id: int, service: JobServiceDep) -> ComputeJobOut:
    return await service.resume(job_id)


@router.post(
    "/{job_id}/migrate",
    response_model=ComputeJobOut,
    summary="迁移暂停任务到其他资源池并恢复",
    dependencies=[manage_only],
)
async def migrate_job(
    job_id: int,
    payload: JobMigrateIn,
    service: JobServiceDep,
) -> ComputeJobOut:
    return await service.migrate(job_id, payload)


@router.post("/{job_id}/cancel", response_model=ComputeJobOut, summary="取消任务")
async def cancel_job(job_id: int, service: JobServiceDep, user: CurrentUser) -> ComputeJobOut:
    scope = customer_scope(user)
    if scope is not None:
        assert_owner(scope, (await service.get_job(job_id)).customer_id, "任务")
    return await service.cancel(job_id)
