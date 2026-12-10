"""工作单元（Unit of Work）：聚合一次请求内的所有 Repository，统一事务边界。

为什么需要 UoW：
- Service 层禁止直接持有 Session（架构约束），但需要跨多张表协作；
- 事务应在“请求成功”时提交、异常时回滚，而不是散落在每个 Service 方法里；
- UoW 作为依赖注入进 Service，测试时可用内存实现替换，天然可测。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.agent_action import AgentActionRepository
from app.repositories.agent_config import AgentConfigRepository
from app.repositories.agent_run import AgentRunRepository
from app.repositories.agent_step import AgentStepRepository
from app.repositories.alert import AlertRepository
from app.repositories.alert_report import AlertReportRepository
from app.repositories.billing_order import BillingOrderRepository
from app.repositories.chat_message import ChatMessageRepository
from app.repositories.chat_session import ChatSessionRepository
from app.repositories.compute_job import ComputeJobRepository
from app.repositories.device import DeviceRepository
from app.repositories.device_metric import DeviceMetricRepository
from app.repositories.energy_metric import EnergyMetricRepository
from app.repositories.kb_chunk import KbChunkRepository
from app.repositories.kb_document import KbDocumentRepository
from app.repositories.kb_eval_case import KbEvalCaseRepository
from app.repositories.kb_eval_run import KbEvalRunRepository
from app.repositories.kb_eval_run_item import KbEvalRunItemRepository
from app.repositories.model_service import ModelServiceRepository
from app.repositories.org import OrgRepository
from app.repositories.pool_quota import PoolQuotaRepository
from app.repositories.resource_pool import ResourcePoolRepository
from app.repositories.role_permission import RolePermissionRepository
from app.repositories.service_plan import ServicePlanRepository
from app.repositories.user import UserRepository
from app.repositories.user_audit_log import UserAuditLogRepository
from app.repositories.wallet import WalletRepository
from app.repositories.wallet_transaction import WalletTransactionRepository


class UnitOfWork:
    """一次请求 = 一个事务。Repository 在此集中创建，Service 按需取用。"""

    def __init__(self, session: AsyncSession) -> None:
        # session 保持私有：Service 只能看到下面的 Repository 门户
        self._session = session
        self.users = UserRepository(session)
        self.user_audit_logs = UserAuditLogRepository(session)
        self.orgs = OrgRepository(session)
        self.role_permissions = RolePermissionRepository(session)
        self.devices = DeviceRepository(session)
        self.pools = ResourcePoolRepository(session)
        self.pool_quotas = PoolQuotaRepository(session)
        self.jobs = ComputeJobRepository(session)
        self.energy_metrics = EnergyMetricRepository(session)
        self.billing_orders = BillingOrderRepository(session)
        self.service_plans = ServicePlanRepository(session)
        self.wallets = WalletRepository(session)
        self.wallet_txns = WalletTransactionRepository(session)
        self.device_metrics = DeviceMetricRepository(session)
        self.alerts = AlertRepository(session)
        self.alert_reports = AlertReportRepository(session)
        self.kb_documents = KbDocumentRepository(session)
        self.kb_chunks = KbChunkRepository(session)
        self.kb_eval_cases = KbEvalCaseRepository(session)
        self.kb_eval_runs = KbEvalRunRepository(session)
        self.kb_eval_run_items = KbEvalRunItemRepository(session)
        self.chat_sessions = ChatSessionRepository(session)
        self.chat_messages = ChatMessageRepository(session)
        self.agent_runs = AgentRunRepository(session)
        self.agent_steps = AgentStepRepository(session)
        self.agent_actions = AgentActionRepository(session)
        self.agent_configs = AgentConfigRepository(session)
        self.model_services = ModelServiceRepository(session)

    async def commit(self) -> None:
        """提交事务（由依赖在请求成功返回后调用）。"""
        await self._session.commit()

    async def rollback(self) -> None:
        """回滚事务（由依赖在异常路径调用）。"""
        await self._session.rollback()
