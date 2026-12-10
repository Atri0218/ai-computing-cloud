"""演示数据播种：让本地前后端联调一开始就有数据可看。

设计文档只定义了表结构与接口，没有给样例数据；空库跑起来每个页面都是空表，
既看不出前端字段映射对不对，也验证不了枚举取值。这个脚本按服务层（而不是直插 SQL）
写入一批覆盖各枚举取值的数据，因此它同时是一次「schema 还收得住吗」的回归检查。

每一段都先查存在性再写入，所以可以反复执行：中断后重跑只补缺失的部分，
不会重复插入，也不需要清库。

用法：
    python scripts/seed_demo.py
"""

from __future__ import annotations

import asyncio
import os
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal

from app.core.config import get_settings
from app.db.session import dispose_engine, get_session_factory, init_engine
from app.db.uow import UnitOfWork
from app.schemas.alert import AlertCreate, AlertHandleIn
from app.schemas.alert_report import AlertReportCreate
from app.schemas.billing import BillingOrderCreate, BillingOrderUpdate
from app.schemas.device import DeviceCreate, DeviceMetricCreate
from app.schemas.energy import EnergyMetricCreate
from app.schemas.job import JobStatusUpdate, JobSubmitIn
from app.schemas.org import OrgCreate
from app.schemas.pool import QuotaAllocateIn, ResourcePoolCreate
from app.schemas.user import ROLES, UserCreate, UserUpdate
from app.services.alert import AlertService
from app.services.alert_report import AlertReportService
from app.services.billing import DEFAULT_SERVICE_PLANS, BillingService
from app.services.compute_job import ComputeJobService
from app.services.device import DeviceService
from app.services.energy import EnergyService
from app.services.org import OrgService
from app.services.rbac import DEFAULT_PERMISSION_ROLES
from app.services.resource_pool import ResourcePoolService
from app.services.user import UserService
from app.services.wallet import WalletService

CUSTOMERS = [
    ("aliyun_lab", "阿里云研科技", "13800000001"),
    ("adlab_vla", "智驾视觉实验室", "13800000002"),
    ("bio_docking", "生物医药计算中心", "13800000003"),
]
STAFF = [("ops_wang", "王运维", "operator"), ("sched_li", "李调度", "scheduler")]

# 机构档案：平台运营方一个，客户单位每家一个。t_user.org_id 只有列没有表，
# 这一段补上"这个 ID 是谁"，否则机构页只能显示一个裸数字。
ORGS = [
    ("ORG-PLATFORM", "智算云", "平台运营方：管理员、运维工程师、调度员"),
    ("ORG-ALIYUN", "阿里云研科技", "客户单位"),
    ("ORG-VLA", "智驾视觉实验室", "客户单位"),
    ("ORG-BIO", "生物医药计算中心", "客户单位"),
]
# 演示账号 → 机构编码。重跑会把这几个账号归位（手工改过它们归属的会被覆盖），
# 非演示账号一律不动。admin 由 scripts/seed_user.py 建，这里只负责把它挂进平台机构。
DEMO_ORG_OF = {
    "admin": "ORG-PLATFORM",
    "ops_wang": "ORG-PLATFORM",
    "sched_li": "ORG-PLATFORM",
    "aliyun_lab": "ORG-ALIYUN",
    "adlab_vla": "ORG-VLA",
    "bio_docking": "ORG-BIO",
}
# 公开仓库不再写死口令：留空时随机生成，运行结束只打印一次。
DEMO_PASSWORD = os.getenv("SEED_DEMO_PASSWORD") or secrets.token_urlsafe(16)
# 演示余额：够把 8 个任务全部预付掉还有富余，让客户中心一眼就有"能充值、能扣款"的样子
DEMO_CREDIT = Decimal("20000")

POOLS = [
    # A/B 两个池下面挂着客户的 CPU 配额（见 QUOTAS），按"GPU 池不带 CPU 总量"这条
    # 接口层绑定它们就必须是混合池；C 只发 CPU，保持纯 CPU 池，三种类型里至少各有一个。
    ("POOL-GPU-A", "GPU 训练池 A", "hybrid", 64, 1024),
    ("POOL-GPU-B", "GPU 推理池 B", "hybrid", 32, 512),
    ("POOL-CPU-C", "CPU 数据池 C", "cpu", 0, 2048),
    # 容量预测现场演示：A 的容量较紧，B 的容量充足，用于同一条预测路径展示
    # “建议扩容”和“暂不扩容”两种业务结论。两个池不参与后续固定配额分配。
    ("POOL-FORECAST-EXPAND", "容量预测演示池 A（预计扩容）", "hybrid", 32, 512),
    ("POOL-FORECAST-SUFFICIENT", "容量预测演示池 B（容量充足）", "hybrid", 128, 2048),
]
# 池下标 / 客户下标 / GPU 上限 / CPU 上限。
# 配额是"上限"不是"预留"，不吃池子余量；但任务提交要受它约束，
# 所以额度必须盖得住下面 JOBS 里同客户同池的并发峰值：
# 客户 0 在池 A 峰值 12 卡 / 96 核，客户 1 在池 B 峰值 17 卡 / 136 核。
QUOTAS = [(0, 0, 16, 128), (1, 1, 20, 160), (2, 2, 0, 128)]

# 设备编码 / 类型 / 机柜 / 状态 / 核数 / 内存 / GPU 型号；状态覆盖四种取值
DEVICES = [
    ("SRV-A01", "server", "R01", "running", 64, 512, None),
    ("SRV-A02", "server", "R01", "running", 64, 512, None),
    ("SRV-A03", "server", "R01", "idle", 48, 256, None),
    ("SRV-B01", "server", "R02", "maintenance", 64, 512, None),
    ("GPU-A01", "gpu", "R01", "running", 0, 256, "A800-80G"),
    ("GPU-A02", "gpu", "R01", "running", 0, 256, "A800-80G"),
    ("GPU-A03", "gpu", "R02", "idle", 0, 256, "H800-80G"),
    ("GPU-B01", "gpu", "R02", "fault", 0, 128, "A100-40G"),
    ("GPU-B02", "gpu", "R03", "running", 0, 128, "L40S"),
    ("STO-A01", "storage", "R03", "running", 16, 128, None),
    ("STO-A02", "storage", "R03", "idle", 16, 128, None),
    ("NET-A01", "network", "R01", "running", 8, 32, None),
    ("NET-B01", "network", "R02", "idle", 8, 32, None),
]

JOBS = [
    # 客户下标, 类型, GPU, CPU, 优先级, 最终状态
    (0, "training", 8, 64, 3, "running"),
    (0, "training", 4, 32, 2, "succeeded"),
    (0, "inference", 2, 16, 1, "succeeded"),
    (1, "training", 16, 128, 3, "running"),
    (1, "data", 0, 96, 2, "queued"),
    (1, "inference", 1, 8, 1, "failed"),
    (2, "training", 8, 64, 2, "succeeded"),
    (2, "data", 0, 32, 1, "canceled"),
]

ENERGY_DAYS = 90
METRIC_HOURS = 6


async def main() -> None:
    await init_engine()
    factory = get_session_factory()
    try:
        async with factory() as session:
            uow = UnitOfWork(session)
            users = UserService(uow)
            orgs = OrgService(uow)
            pools = ResourcePoolService(uow)
            devices = DeviceService(uow)
            jobs = ComputeJobService(uow)
            billing = BillingService(uow)
            energy = EnergyService(uow)
            alerts = AlertService(uow)
            alert_reports = AlertReportService(uow)
            wallets = WalletService(uow)

            if await uow.users.get_by_username("admin") is None:
                raise SystemExit("请先执行 scripts/seed_user.py 创建 admin")

            # ---------------- 机构 ----------------
            org_ids: dict[str, int] = {}
            for org_code, org_name, org_desc in ORGS:
                matched = await uow.orgs.list_all(filters={"org_code": org_code}, order_by="id")
                if matched:
                    org_ids[org_code] = matched[0].id
                    continue
                created_org = await orgs.create_org(
                    OrgCreate(org_code=org_code, name=org_name, description=org_desc)
                )
                org_ids[org_code] = created_org.id

            # ---------------- 用户 ----------------
            customer_ids: list[int] = []
            for username, real_name, phone in CUSTOMERS:
                existing = await uow.users.get_by_username(username)
                if existing is None:
                    created = await users.create_user(
                        UserCreate(
                            username=username,
                            password=DEMO_PASSWORD,
                            real_name=real_name,
                            role="customer",
                            phone=phone,
                            org_id=org_ids[DEMO_ORG_OF[username]],
                        )
                    )
                    customer_ids.append(created.id)
                else:
                    customer_ids.append(existing.id)

            staff_ids: dict[str, int] = {}
            for username, real_name, role in STAFF:
                existing = await uow.users.get_by_username(username)
                if existing is None:
                    created = await users.create_user(
                        UserCreate(
                            username=username,
                            password=DEMO_PASSWORD,
                            real_name=real_name,
                            role=role,
                            phone="13900000001" if role == "operator" else None,
                            org_id=org_ids[DEMO_ORG_OF[username]],
                        )
                    )
                    staff_ids[role] = created.id
                else:
                    staff_ids[role] = existing.id

            # 老库归位：机构表建起来之前，演示账号的 org_id 是手填的 1，
            # 三个客户和运营人员全挤在同一个"机构"里。这里按 DEMO_ORG_OF 重挂一次。
            for username, org_code in DEMO_ORG_OF.items():
                demo_user = await uow.users.get_by_username(username)
                if demo_user is not None and demo_user.org_id != org_ids[org_code]:
                    await users.update_user(demo_user.id, UserUpdate(org_id=org_ids[org_code]))

            # ---------------- 资源池 ----------------
            pool_ids = []
            for code, name, pool_type, gpu, cpu in POOLS:
                matched = await uow.pools.list_all(filters={"pool_code": code}, order_by="id")
                if matched:
                    pool_ids.append(matched[0].id)
                    continue
                created = await pools.create_pool(
                    ResourcePoolCreate(
                        pool_code=code,
                        pool_name=name,
                        pool_type=pool_type,
                        total_gpu=gpu,
                        total_cpu=cpu,
                    )
                )
                pool_ids.append(created.id)

            # 配额是"上限"，不再吃池子余量，所以这里可以放心多配几条。
            # 幂等靠 (池, 客户) 这条业务键：已存在就跳过——allocate_quota 对重复分配是 409，
            # 不先查一遍会让第二次执行直接中断。
            existing = await uow.pool_quotas.list_all(limit=500)
            existing_pairs = {(item.pool_id, item.customer_id) for item in existing}
            for pool_index, customer_index, gpu_limit, cpu_limit in QUOTAS:
                pair = (pool_ids[pool_index], customer_ids[customer_index])
                if pair in existing_pairs:
                    continue
                await pools.allocate_quota(
                    QuotaAllocateIn(
                        pool_id=pair[0],
                        customer_id=pair[1],
                        gpu_limit=gpu_limit,
                        cpu_limit=cpu_limit,
                        note="演示数据初始化",
                    )
                )

            # ---------------- 设备 ----------------
            device_ids: list[int] = []
            # 告警内容要写设备编码，所以 id -> 编码的对照一路带到下面
            device_codes: dict[int, str] = {}
            if await uow.devices.count() == 0:
                for code, device_type, rack_id, status, cores, memory, gpu_model in DEVICES:
                    device = await devices.create_device(
                        DeviceCreate(
                            device_code=code,
                            device_type=device_type,
                            rack_id=rack_id,
                            status=status,
                            cpu_cores=cores,
                            memory_gb=memory,
                            gpu_model=gpu_model,
                            model=f"{device_type.upper()}-GEN5",
                        )
                    )
                    device_ids.append(device.id)
                    device_codes[device.id] = device.device_code
            else:
                existing = await uow.devices.list_all(order_by="id")
                device_ids = [item.id for item in existing]
                device_codes = {item.id: item.device_code for item in existing}

            # ---------------- 设备指标 ----------------
            if await uow.device_metrics.count() == 0:
                now = datetime.now().replace(minute=0, second=0, microsecond=0)
                # 曲线只画最近几个整点：够填满实时折线图与机柜热力图，又不至于灌爆开发库
                for offset in range(METRIC_HOURS):
                    collect = now - timedelta(hours=offset)
                    for index, device_id in enumerate(device_ids):
                        for metric_type in ("cpu", "gpu", "memory", "temp"):
                            base = 20 + (index * 7 + offset * 13) % 60
                            await devices.report_metric(
                                DeviceMetricCreate(
                                    device_id=device_id,
                                    metric_type=metric_type,
                                    usage_rate=Decimal(base + (5 if metric_type == "temp" else 0)),
                                    metric_value=Decimal(base) / 10,
                                    collect_time=collect,
                                )
                            )

            # ---------------- 钱包 ----------------
            # 必须排在任务之前：提交任务会从余额里扣预付金额，0 元客户会被直接拒。
            # 只给"一分没有"的户补钱，已有余额的一律不碰——那是真实充值，播种无权覆盖。
            for customer_id in customer_ids:
                if (await wallets.get_wallet(customer_id)).balance == 0:
                    await wallets.recharge(customer_id, DEMO_CREDIT, "演示数据初始充值")

            # ---------------- 任务 ----------------
            job_ids: list[int] = []
            if await uow.jobs.count() == 0:
                # 播种期间关掉自动起调：JOBS 里那行 queued 是"排队中长什么样"的样本，
                # 按默认口径（提交即 running）它就没了。只影响本进程，真实提交照旧自动起调。
                get_settings().auto_schedule = False
                for customer_index, job_type, gpu_num, cpu_num, priority, final_status in JOBS:
                    # 数据作业只要 CPU，落 CPU 池；训练/推理在两个 GPU 池之间分
                    pool_index = 2 if job_type == "data" else customer_index % 2
                    submitted = await jobs.submit(
                        JobSubmitIn(
                            pool_id=pool_ids[pool_index],
                            job_type=job_type,
                            customer_id=customer_ids[customer_index],
                            gpu_num=gpu_num,
                            cpu_num=cpu_num,
                            priority=priority,
                            framework="PyTorch" if job_type != "data" else "Spark",
                            estimated_hours=8,
                        )
                    )
                    job_ids.append(submitted.id)
                    if final_status == "queued":
                        continue
                    await jobs.update_status(submitted.id, JobStatusUpdate(status="running"))
                    if final_status != "running":
                        await jobs.update_status(submitted.id, JobStatusUpdate(status=final_status))
            else:
                job_ids = [item.id for item in await uow.jobs.list_all(order_by="id")]

            # ---------------- 服务套餐 ----------------
            for plan in DEFAULT_SERVICE_PLANS:
                if await uow.service_plans.exists(code=plan.code):
                    continue
                await billing.create_plan(plan)

            # ---------------- 角色权限矩阵 ----------------
            # 只在表为空时铺默认值。这张表是配置而不是演示数据：管理员在"角色管理"上
            # 改过勾选之后，重跑播种脚本不能把他们的改动冲回默认矩阵，所以这里不删不改，
            # 缺了才补。正常路径由迁移 d2b4a7c91e58 播种，这段只服务"用 create_db 建库、
            # 没跑 alembic"的环境。
            if not await uow.role_permissions.list_pairs():
                for role in ROLES:
                    await uow.role_permissions.grant(
                        role,
                        [code for code, roles in DEFAULT_PERMISSION_ROLES.items() if role in roles],
                    )
                await uow.commit()

            # ---------------- 订单 ----------------
            # 提交任务时已自动出过一张预付单（source=job_prepay、status=paid），这一段补的是
            # 线下补录账：只有手工单才是待支付，客户中心的「支付」按钮要有可点的目标，
            # 状态列也要三种取值都有样本。判断按客户走，不能用全表 count——
            # 预付单会让 count 一上来就非 0，第二次播种就什么都不做了。
            if job_ids:
                manual = await uow.billing_orders.list_all(
                    filters={"source": "manual"}, order_by="id"
                )
                billed = {order.customer_id for order in manual}
                statuses = ("unpaid", "paid", "settled")
                billing_types = ("hourly", "metered", "package")
                for index, customer_id in enumerate(customer_ids):
                    if customer_id in billed:
                        continue
                    order = await billing.create_order(
                        BillingOrderCreate(
                            customer_id=customer_id,
                            job_id=job_ids[index % len(job_ids)],
                            billing_type=billing_types[index % 3],
                            unit_price=Decimal("12.5000"),
                            total_amount=Decimal("0"),
                            status="unpaid",
                        )
                    )
                    # 状态机只认 unpaid→paid→settled 单向推进，跳级会被拒，所以分两步推
                    target = statuses[index % 3]
                    if target != "unpaid":
                        await billing.update_order(order.id, BillingOrderUpdate(status="paid"))
                    if target == "settled":
                        await billing.update_order(order.id, BillingOrderUpdate(status="settled"))

            # ---------------- 能效 ----------------
            if await uow.energy_metrics.count() == 0:
                first_day = date.today() - timedelta(days=ENERGY_DAYS - 1)
                for day_offset in range(ENERGY_DAYS):
                    it_energy = Decimal(9000 + (day_offset % 7) * 350)
                    cooling = Decimal(2700 + (day_offset % 5) * 180)
                    await energy.report(
                        EnergyMetricCreate(
                            record_date=first_day + timedelta(days=day_offset),
                            it_energy=it_energy,
                            cooling_energy=cooling,
                            total_energy=it_energy + cooling,
                        )
                    )

            # ---------------- 告警 ----------------
            if await uow.alerts.count() == 0 and device_ids:
                levels = ("info", "warning", "critical")
                types_ = ("temp", "load", "offline", "network")
                now = datetime.now()
                for index, device_id in enumerate(device_ids[:8]):
                    alert_type = types_[index % 4]
                    code = device_codes[device_id]
                    alert = await alerts.create_alert(
                        AlertCreate(
                            device_id=device_id,
                            alert_type=alert_type,
                            level=levels[index % 3],
                            content=f"演示告警：设备 {code} 触发 {alert_type} 阈值",
                            alert_time=now - timedelta(hours=index, minutes=20),
                        )
                    )
                    if index % 3 == 0:
                        await alerts.handle(
                            alert.id, staff_ids["operator"], AlertHandleIn(status="resolved")
                        )

            # ---------------- 报障 ----------------
            # 刻意留两条「待分诊」而不是替运维分诊完：分诊台一进去就有活可干，
            # 演示「客户报障 -> 运维定性 -> 告警台账多一条」这条链路不用先造数据。
            # 挂在还在跑的任务上，结单的任务报障读起来像事后补账。
            if await uow.alert_reports.count() == 0:
                seed_jobs = await uow.jobs.list_all(
                    filters={"status": "running"}, order_by="id", limit=2
                )
                if not seed_jobs:
                    seed_jobs = await uow.jobs.list_all(order_by="id", limit=2)
                texts = (
                    "训练到 3000 步以后 loss 不再下降，前 500 步是正常的",
                    "同一份数据重跑两次结果差了一个数量级，怀疑节点不稳定",
                )
                for index, job in enumerate(seed_jobs[:2]):
                    await alert_reports.create_report(
                        AlertReportCreate(job_id=job.id, content=texts[index % 2]), scope=None
                    )

            await uow.commit()
            for name, repo in (
                ("机构", uow.orgs),
                ("客户", uow.users),
                ("资源池", uow.pools),
                ("设备", uow.devices),
                ("任务", uow.jobs),
                ("钱包", uow.wallets),
                ("订单", uow.billing_orders),
                ("能效", uow.energy_metrics),
                ("告警", uow.alerts),
                ("报障", uow.alert_reports),
            ):
                print(f"{name}: {await repo.count()}")
            customer_names = " / ".join(username for username, _, _ in CUSTOMERS)
            staff_names = " / ".join(username for username, _, _ in STAFF)
            print("演示账号：admin（管理员，口令见 seed_user.py 的输出或 SEED_ADMIN_PASSWORD）")
            print(f"          {staff_names} / {DEMO_PASSWORD}（运维、调度）")
            print(f"          {customer_names} / {DEMO_PASSWORD}（客户）")
    finally:
        # 必须显式 dispose：aiomysql 的清理协程若在事件循环关闭后才跑，
        # 在 Windows 上会报 "Event loop is closed"
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
