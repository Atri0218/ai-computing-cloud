"""内置任务调度器：应用生命周期里的周期扫描。

为什么要有它：``POST /jobs`` 提交时已经选好池、扣过算力、落库即 running，
但"时间到了自动结单"必须有人在到期之后动手，否则 ``t_resource_pool.used_gpu/
used_cpu`` 只增不减，攒够之后池显示已满、空闲算力却用不上，新任务只能排队。
真实集群里这一步由 K8s/Slurm 回调 ``PATCH /jobs/{id}/status``，本平台不接外部
调度器，所以自己扫。

本模块不含业务判断（判断都在 ``ComputeJobService.sweep``），只负责三件事：
什么时候建一个工作单元、跑一轮、再睡多久。
"""

from __future__ import annotations

import asyncio
from contextlib import suppress

from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.session import get_session_factory
from app.db.uow import UnitOfWork
from app.services.compute_job import ComputeJobService

settings = get_settings()
logger = get_logger("scheduler")


async def sweep_once() -> int:
    """独立会话跑一轮扫描，返回本轮处理的条数（0 表示无事发生）。

    每轮一个新会话：扫描之间不共享事务，上一轮的行锁在这一轮开始前必定已释放。
    """
    factory = get_session_factory()
    async with factory() as session:
        report = await ComputeJobService(UnitOfWork(session)).sweep()
    changed = report.finished + report.started
    if changed:
        logger.info("调度扫描：自动结单 %s 个，排队起调 %s 个", report.finished, report.started)
    return changed


async def run_scheduler_loop() -> None:
    """周期扫描，直到任务被取消。

    任何一轮失败只告警、不退出：数据库抖一下就让调度器永久停摆，比少结单几个任务
    严重得多——而且从接口上完全看不出来（所有请求照常返回 200）。
    """
    tick = settings.scheduler_tick_seconds
    logger.info("内置调度器已启动，扫描间隔 %s 秒", tick)
    while True:
        await asyncio.sleep(tick)
        try:
            await sweep_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 驱动/网络异常类型很杂，必须全兜住才能保住循环
            logger.warning("调度扫描失败（下一轮继续）：%s: %s", exc.__class__.__name__, exc)


def start_scheduler_loop() -> asyncio.Task[None] | None:
    """在 lifespan 里启动调度循环；条件不满足时返回 None（交给人工或外部调度器）。"""
    if not settings.auto_schedule:
        logger.info("auto_schedule=false，内置调度器未启动（任务需人工或外部调度推进）")
        return None
    try:
        get_session_factory()
    except RuntimeError:
        # init_engine() 探库失败时应用照常启动（/healthz、/docs 要活着），此时没有库可扫。
        # 这里直接不启动，而不是留着循环每 5 秒告一次：刷屏会把真正的错误埋掉。
        logger.warning("数据库引擎未初始化，内置调度器不启动（原因见启动时的连接失败日志）")
        return None
    return asyncio.create_task(run_scheduler_loop(), name="job-scheduler")


async def stop_scheduler_loop(task: asyncio.Task[None] | None) -> None:
    """停机时收掉循环：取消后必须 await，否则任务会在事件循环关闭的最后一刻才跑完。"""
    if task is None:
        return
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
