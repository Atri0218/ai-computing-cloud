"""依赖注入集合：所有跨层组装都在这里完成，Router 只声明需要什么。

设计要点：
1. UoW 依赖负责事务边界（成功 commit / 异常 rollback）；
2. Service 通过工厂函数注入，便于测试时 dependency_overrides 替换；
3. 权限以 ``require_permissions("code")`` 声明式挂载，Router 不写 if。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Query, Request
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.pagination import PaginationParams, get_pagination
from app.core.security import TOKEN_TYPE_ACCESS, assert_token_version, decode_token
from app.db.session import get_session
from app.db.uow import UnitOfWork
from app.exceptions import NotFoundError, PermissionDeniedError, UnauthorizedError
from app.models.user import User
from app.services.agent_actions import AgentActionService
from app.services.agent_platform import AgentPlatformService
from app.services.agent_tools import AgentToolService
from app.services.agents import AgentService
from app.services.alert import AlertService
from app.services.alert_report import AlertReportService
from app.services.audit_logs import AuditLogService, SystemLogService
from app.services.auth import AuthService
from app.services.billing import BillingService
from app.services.chat import ChatService
from app.services.compute_job import ComputeJobService
from app.services.dashboard import DashboardService
from app.services.device import DeviceService
from app.services.energy import EnergyService
from app.services.kb import KbService
from app.services.kb_eval_ledger import KbEvalLedgerService
from app.services.org import OrgService
from app.services.rbac import RbacService
from app.services.resource_pool import ResourcePoolService
from app.services.user import UserService
from app.services.wallet import WalletService

oauth2_scheme = OAuth2PasswordBearer(
    tokenUrl=f"{settings.api_v1_prefix}/auth/login", auto_error=True
)


# ----------------------------- 事务 / 会话 -----------------------------
async def get_uow(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AsyncGenerator[UnitOfWork, None]:
    """一次请求一个会话/事务：正常返回即提交，抛异常即回滚。

    一次请求只开一个会话，所以服务层的多次 ``commit`` 仍落在同一连接、同一事务序列上，
    不用为每一步单独取连接。

    但这次收尾提交只是**兜底**，不是写路径的提交点：FastAPI 把依赖的收尾排在
    响应交付之后执行，只靠它就会出现"客户端已收到 200，事务还没落"的空档，
    行锁也会被响应的序列化时间拖长。约定是服务层写完立刻
    ``await self._uow.commit()``（见 tests/test_transaction_boundaries.py 的结构守卫），
    这里保留的那次提交负责只读请求与跨服务编排的收尾。
    """
    uow = UnitOfWork(session)
    try:
        yield uow
        await uow.commit()
    except Exception:
        await uow.rollback()
        raise


UowDep = Annotated[UnitOfWork, Depends(get_uow)]
PaginationDep = Annotated[PaginationParams, Depends(get_pagination)]

# 列表接口的关键字参数集中在这里，避免每个 router 各写一份校验。
# 上限 64：LIKE 前置通配走不了索引，更长的串只会拖慢查询，不会搜得更准。
# 默认值必须写在函数签名里（keyword: KeywordDep = None）——FastAPI 禁止
# Annotated 内的 Query(default=...)，注册路由时会直接断言失败。
KeywordDep = Annotated[
    str | None,
    Query(max_length=64, description="关键字，模糊匹配编码/名称等可读字段"),
]


# ------------------------------ 当前用户 ------------------------------
async def get_current_user(
    request: Request,
    token: Annotated[str, Depends(oauth2_scheme)],
    uow: UowDep,
) -> User:
    """解析 Bearer token 并加载用户实体。"""
    payload = decode_token(token, expected_type=TOKEN_TYPE_ACCESS)
    user = await uow.users.get(int(payload["sub"]))
    if user is None or user.status != "enabled":
        raise UnauthorizedError("用户不存在或已停用")
    assert_token_version(payload, user.token_version)
    request.state.user_id = user.id
    request.state.username = user.username
    request.state.role = user.role
    request.state.org_id = user.org_id
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
AccessToken = Annotated[str, Depends(oauth2_scheme)]


# ------------------------------- 权限 -------------------------------
# 角色 -> 权限码的矩阵存在 t_role_permission 里，管理员可在"系统管理 > 角色管理"上改；
# app/services/rbac.py 的 DEFAULT_PERMISSION_ROLES 只在两种场合出场：建表时的播种源，
# 以及那张表一行都没有时的兜底（迁移还没跑到的环境不该整个平台 403）。
# 所以这里不再导入那份常量，鉴权一律走 RbacService 查库。


def require_permissions(*codes: str) -> Callable[..., Awaitable[User]]:
    """声明式权限依赖工厂。用法：``dependencies=[Depends(require_permissions("device:manage"))]``。

    矩阵改成查库之后，这里不能再把"哪些角色Allowed"算成闭包里的常量：那次计算发生在
    import 阶段，管理员在页面上改了矩阵，正在跑的进程会继续按启动时的那份判断，
    症状是"保存成功但 403 还在"，而且重启才生效。改成每个请求读一次
    ``t_role_permission``（几十行、走索引），矩阵一改，下一个请求就是新规则。
    """
    requested: tuple[str, ...] = codes

    async def _dependency(user: CurrentUser, uow: UowDep) -> User:
        allowed = await RbacService(uow).roles_for(requested)
        if user.role not in allowed:
            raise PermissionDeniedError("当前角色无权访问该接口")
        return user

    return _dependency


def customer_scope(user: User) -> int | None:
    """数据隔离口径：customer 角色只能访问自己的账单与任务，其余角色返回 None 表示不额外限制。

    为什么必须在读取侧写死：``billing:view`` / ``job:view`` 同时授给了客户与运营/调度角色，
    而订单、账单、任务都按 customer_id 存。只靠前端传 customer_id 等于没有隔离——
    客户把参数留空就能拉到全平台账单，填别人的 ID 就能看到别人的消费。
    权限码管"能不能进这个接口"，这里管"进来之后能看到哪些行"。
    """
    return user.id if user.role == "customer" else None


def assert_owner(scope: int | None, owner_id: int | None, resource: str = "资源") -> None:
    """单条资源的归属校验：不属于当前客户时按“不存在”处理，避免泄露他人 ID 是否存在。"""
    if scope is not None and owner_id != scope:
        raise NotFoundError(resource)


# ------------------------------ Service ------------------------------
def get_auth_service(uow: UowDep) -> AuthService:
    return AuthService(uow)


def get_audit_log_service(uow: UowDep) -> AuditLogService:
    return AuditLogService(uow)


def get_system_log_service() -> SystemLogService:
    return SystemLogService()


def get_user_service(uow: UowDep) -> UserService:
    return UserService(uow)


def get_org_service(uow: UowDep) -> OrgService:
    return OrgService(uow)


def get_rbac_service(uow: UowDep) -> RbacService:
    return RbacService(uow)


def get_device_service(uow: UowDep) -> DeviceService:
    return DeviceService(uow)


def get_pool_service(uow: UowDep) -> ResourcePoolService:
    return ResourcePoolService(uow)


def get_job_service(uow: UowDep) -> ComputeJobService:
    return ComputeJobService(uow)


def get_energy_service(uow: UowDep) -> EnergyService:
    return EnergyService(uow)


def get_billing_service(uow: UowDep) -> BillingService:
    return BillingService(uow)


def get_wallet_service(uow: UowDep) -> WalletService:
    return WalletService(uow)


def get_alert_service(uow: UowDep) -> AlertService:
    return AlertService(uow)


def get_alert_report_service(uow: UowDep) -> AlertReportService:
    return AlertReportService(uow)


def get_dashboard_service(uow: UowDep) -> DashboardService:
    return DashboardService(uow)


def get_kb_service(uow: UowDep) -> KbService:
    return KbService(uow)


def get_kb_eval_ledger_service(uow: UowDep) -> KbEvalLedgerService:
    return KbEvalLedgerService(uow)


def get_chat_service(uow: UowDep) -> ChatService:
    """对话服务自带一个 KbService：检索必须走知识库那条已验证的链路，
    共用同一个 uow，不额外开事务。"""
    return ChatService(uow, kb=KbService(uow))


def get_agent_tool_service(uow: UowDep) -> AgentToolService:
    return AgentToolService(uow)


def get_agent_service(uow: UowDep) -> AgentService:
    return AgentService(uow, kb=KbService(uow))


def get_agent_action_service(uow: UowDep) -> AgentActionService:
    return AgentActionService(uow)


def get_agent_platform_service(uow: UowDep) -> AgentPlatformService:
    return AgentPlatformService(uow)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
AuditLogServiceDep = Annotated[AuditLogService, Depends(get_audit_log_service)]
UserServiceDep = Annotated[UserService, Depends(get_user_service)]
OrgServiceDep = Annotated[OrgService, Depends(get_org_service)]
RbacServiceDep = Annotated[RbacService, Depends(get_rbac_service)]
DeviceServiceDep = Annotated[DeviceService, Depends(get_device_service)]
PoolServiceDep = Annotated[ResourcePoolService, Depends(get_pool_service)]
JobServiceDep = Annotated[ComputeJobService, Depends(get_job_service)]
EnergyServiceDep = Annotated[EnergyService, Depends(get_energy_service)]
BillingServiceDep = Annotated[BillingService, Depends(get_billing_service)]
WalletServiceDep = Annotated[WalletService, Depends(get_wallet_service)]
AlertServiceDep = Annotated[AlertService, Depends(get_alert_service)]
AlertReportServiceDep = Annotated[AlertReportService, Depends(get_alert_report_service)]
DashboardServiceDep = Annotated[DashboardService, Depends(get_dashboard_service)]
KbServiceDep = Annotated[KbService, Depends(get_kb_service)]
KbEvalLedgerDep = Annotated[KbEvalLedgerService, Depends(get_kb_eval_ledger_service)]
ChatServiceDep = Annotated[ChatService, Depends(get_chat_service)]
AgentToolServiceDep = Annotated[AgentToolService, Depends(get_agent_tool_service)]
AgentServiceDep = Annotated[AgentService, Depends(get_agent_service)]
AgentActionServiceDep = Annotated[AgentActionService, Depends(get_agent_action_service)]
AgentPlatformServiceDep = Annotated[AgentPlatformService, Depends(get_agent_platform_service)]
SystemLogServiceDep = Annotated[SystemLogService, Depends(get_system_log_service)]
