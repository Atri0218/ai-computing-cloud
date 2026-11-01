"""评估跑批的后台任务：只负责"同一时刻最多一个"，其余状态都在表里。

为什么必须是"发起 + 轮询"而不是一个同步接口：全量 10 题带生成要 40–70 秒，而前端 axios
的超时是 20 秒（``frontend/src/api/request.js``）。把跑批塞进一次请求的结果只有两种——
要么前端先超时、要么后端跟着把整条链路的超时调大，后者会让所有 kb 接口一起失去超时保护。

为什么锁在进程内而结果在表里：嵌入模型是本地单实例、生成端按 token 计费，
两个跑批并发只会互相排队并把费用翻倍；而"谁在跑"只有本进程知道，
"跑成什么样"必须活得比进程长，所以前者用内存、后者用 t_kb_eval_run。

页面轮询读的是表里的进度（每题提交一次 ``done`` 与 ``current_case_no``），
所以刷新页面、换一个浏览器标签、甚至后端重启之后，历史都还在。
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

from app.core.logging import get_logger
from app.db.session import get_session_factory
from app.db.uow import UnitOfWork
from app.exceptions import ConflictError
from app.services.kb import KbService
from app.services.kb_eval_ledger import KbEvalLedgerService

logger = get_logger("kb_eval")

# 登记行还没落库时的占位：先占住锁再做任何 await，否则两个并发请求会双双通过检查，
# 一起往表里写两条 running，然后同时开始花生成端的钱
_REGISTERING = "（新任务正在登记）"
_RUNNING: str | None = None
_TASKS: set[Any] = set()


def active_run_no() -> str | None:
    return _RUNNING


def _release() -> None:
    global _RUNNING
    _RUNNING = None


async def start(
    ledger: KbEvalLedgerService,
    *,
    k: int,
    k_sweep: list[int],
    generate: bool,
    write_file: bool,
    user_id: int | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """登记跑批并立刻返回 (任务号, 题面)。真正的执行在后台事件循环里继续。

    登记用的是请求自己的会话——问题表为空、用例读不出来这类"根本不该开始"要在
    这次请求的状态码里报出来，而不是让一个注定失败的任务挂在 running 上。
    """
    global _RUNNING
    if _RUNNING is not None:
        raise ConflictError(f"已有评估任务在跑（{_RUNNING}），请等它结束再发起")
    _RUNNING = _REGISTERING
    try:
        run, payloads = await ledger.prepare_run(
            k=k, k_sweep=k_sweep, generate=generate, write_file=write_file, user_id=user_id
        )
    except BaseException:
        _release()
        raise
    _RUNNING = run.run_no
    # 登记用的会话已经随着请求结束退回连接池，后台必须自己拿一条：
    # 一次跑批要开着它写十道题，借请求的会话等于借一条已经还回去的连接。
    _spawn(_execute(run.run_no, payloads))
    return run.run_no, payloads


async def _execute(run_no: str, payloads: list[dict[str, Any]]) -> None:
    """后台执行体。run_batch 自己会把异常收进表里，这里只管兜住会话层的问题。"""
    try:
        factory = get_session_factory()
    except RuntimeError as exc:
        logger.error("评估 %s 起不了会话（引擎未初始化）：%s", run_no, exc)
        _release()
        return
    try:
        async with factory() as session:
            uow = UnitOfWork(session)
            ledger = KbEvalLedgerService(uow)
            run = await ledger.get_run_row(run_no)
            if run is None:
                logger.warning("评估 %s 的记录不见了，跳过这次跑批", run_no)
                return
            await ledger.run_batch(run, payloads, KbService(uow))
    except Exception as exc:  # noqa: BLE001 后台任务的异常没人接，只能在这里记下来
        logger.error("评估 %s 的后台任务异常退出：%s", run_no, exc)
    finally:
        _release()


def _spawn(coro: Coroutine[Any, Any, None]) -> None:
    """持有任务引用：asyncio 只弱引用任务，不存引用的任务可能在跑完前被 GC 掉。"""
    task = asyncio.create_task(coro, name="kb-eval-run")
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def reconcile_on_startup() -> None:
    """启动收尾：把上个进程留下的 running 行判成中断。

    收尾失败不拦启动。三张表是后加的，迁移没跟上时让评估页报一次错就够了，
    为它把整个平台的启动卡住不值得。
    """
    global _RUNNING
    _RUNNING = None
    try:
        async with get_session_factory()() as session:
            await KbEvalLedgerService(UnitOfWork(session)).reconcile_interrupted()
    except Exception as exc:  # noqa: BLE001 收尾是清理动作，失败只记日志
        logger.warning("评估跑批启动收尾跳过：%s: %s", exc.__class__.__name__, exc)


def reset() -> None:
    """测试用：清掉进程内锁，避免用例之间互相看到对方的 running 任务。"""
    _release()
