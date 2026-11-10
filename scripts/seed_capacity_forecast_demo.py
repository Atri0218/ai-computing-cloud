"""为容量预测演示池生成最近 30 天的可复现订单与任务。

数据只写入两个专用演示池，不改变它们的 used_gpu/used_cpu，也不会启动调度器。
订单明确使用 source=manual，容量预测工具会据此标注“演示数据、低置信度”。

用法：
    python scripts/seed_capacity_forecast_demo.py
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from app.db.session import dispose_engine, get_session_factory, init_engine
from app.db.uow import UnitOfWork
from app.models.billing_order import BillingOrder
from app.models.compute_job import ComputeJob

POOL_PROFILES = {
    "POOL-FORECAST-EXPAND": {
        "base_gpu": 15,
        "daily_step": 0.5,
        "weekday_extra": 3,
    },
    "POOL-FORECAST-SUFFICIENT": {
        "base_gpu": 18,
        "daily_step": 0.3,
        "weekday_extra": 2,
    },
}
CUSTOMERS = ("aliyun_lab", "adlab_vla", "bio_docking")
JOB_TYPES = ("training", "inference", "training", "data")
UNIT_PRICE = Decimal("8.5")


async def main() -> None:
    await init_engine()
    factory = get_session_factory()
    today = date.today()
    inserted_jobs = 0
    try:
        async with factory() as session:
            uow = UnitOfWork(session)
            customer_ids: list[int] = []
            for username in CUSTOMERS:
                user = await uow.users.get_by_username(username)
                if user is None:
                    raise SystemExit(f"缺少演示客户 {username}，请先执行 scripts/seed_demo.py")
                customer_ids.append(user.id)

            for pool_code, profile in POOL_PROFILES.items():
                pools = await uow.pools.list_all(filters={"pool_code": pool_code}, limit=1)
                if not pools:
                    raise SystemExit(f"缺少资源池 {pool_code}，请先执行 scripts/seed_demo.py")
                pool = pools[0]
                for index in range(30):
                    target_day = today - timedelta(days=30 - index)
                    job_no = f"FCST{pool.id}{target_day:%Y%m%d}"
                    if await uow.jobs.get_by_job_no(job_no) is not None:
                        continue
                    duration_hours = 4 + index % 4
                    demand_gpu = round(
                        profile["base_gpu"]
                        + index * profile["daily_step"]
                        + (profile["weekday_extra"] if target_day.weekday() < 5 else 0)
                    )
                    start_time = datetime.combine(target_day, time(hour=9))
                    end_time = start_time + timedelta(hours=duration_hours)
                    order_time = start_time - timedelta(minutes=20)
                    customer_id = customer_ids[index % len(customer_ids)]
                    job = await uow.jobs.add(
                        ComputeJob(
                            job_no=job_no,
                            pool_id=pool.id,
                            job_type=JOB_TYPES[index % len(JOB_TYPES)],
                            customer_id=customer_id,
                            gpu_num=demand_gpu,
                            cpu_num=demand_gpu * 8,
                            priority=2,
                            time_limit_minutes=duration_hours * 60,
                            start_time=start_time,
                            end_time=end_time,
                            status="succeeded",
                            queue_hold=False,
                            accumulated_run_seconds=duration_hours * 3600,
                            created_at=order_time,
                            updated_at=end_time,
                        )
                    )
                    amount = (Decimal(demand_gpu) * Decimal(duration_hours) * UNIT_PRICE).quantize(
                        Decimal("0.01")
                    )
                    await uow.billing_orders.add(
                        BillingOrder(
                            order_no=f"BFCST{pool.id}{target_day:%Y%m%d}",
                            customer_id=customer_id,
                            job_id=job.id,
                            billing_type="hourly",
                            unit_price=UNIT_PRICE,
                            total_amount=amount,
                            status="settled",
                            source="manual",
                            created_at=order_time,
                            updated_at=order_time,
                        )
                    )
                    inserted_jobs += 1
            await uow.commit()
    finally:
        await dispose_engine()
    print(f"容量预测演示数据准备完成：新增 {inserted_jobs} 个订单/任务。")


if __name__ == "__main__":
    asyncio.run(main())
