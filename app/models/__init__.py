"""模型包：集中导入全部模型。

为什么必须在 __init__ 中导入：
1. Alembic autogenerate 依赖 Base.metadata 收集到所有表；
2. SQLAlchemy 关系以字符串形式声明（"DeviceMetric"），需所有模型注册后才能解析。
"""

from app.models.agent_action import AgentAction
from app.models.agent_config import AgentConfig
from app.models.agent_run import AgentRun
from app.models.agent_step import AgentStep
from app.models.alert import Alert
from app.models.alert_report import AlertReport
from app.models.billing_order import BillingOrder
from app.models.chat_message import ChatMessage
from app.models.chat_session import ChatSession
from app.models.compute_job import ComputeJob
from app.models.device import Device
from app.models.device_metric import DeviceMetric
from app.models.energy_metric import EnergyMetric
from app.models.kb_chunk import KbChunk
from app.models.kb_document import KbDocument
from app.models.kb_eval_case import KbEvalCase
from app.models.kb_eval_run import KbEvalRun
from app.models.kb_eval_run_item import KbEvalRunItem
from app.models.model_service import ModelService
from app.models.org import Org
from app.models.pool_quota import PoolQuota
from app.models.resource_pool import ResourcePool
from app.models.role_permission import RolePermission
from app.models.service_plan import ServicePlan
from app.models.user import User
from app.models.user_audit_log import UserAuditLog
from app.models.wallet import Wallet
from app.models.wallet_transaction import WalletTransaction

__all__ = [
    "Alert",
    "AlertReport",
    "AgentRun",
    "AgentStep",
    "AgentAction",
    "AgentConfig",
    "BillingOrder",
    "ChatMessage",
    "ChatSession",
    "ComputeJob",
    "Device",
    "DeviceMetric",
    "EnergyMetric",
    "KbChunk",
    "KbDocument",
    "KbEvalCase",
    "KbEvalRun",
    "KbEvalRunItem",
    "ModelService",
    "Org",
    "PoolQuota",
    "ResourcePool",
    "RolePermission",
    "ServicePlan",
    "User",
    "UserAuditLog",
    "Wallet",
    "WalletTransaction",
]
