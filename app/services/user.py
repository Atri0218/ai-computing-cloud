"""用户服务。"""

from __future__ import annotations

from app.core.pagination import PaginationParams
from app.db.uow import UnitOfWork
from app.exceptions import ConflictError, NotFoundError
from app.models.user import User
from app.schemas.common import Page
from app.schemas.user import CustomerOption, UserCreate, UserOut, UserUpdate
from app.services.auth import make_password_hash
from app.services.org import assert_org_exists


class UserService:
    """用户/客户业务编排。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def list_customer_options(self, limit: int = 500) -> list[CustomerOption]:
        """客户下拉选项：只给 id + 展示名，不含手机号等敏感字段。

        建订单、分配配额、筛账单都要按客户选，而完整的 /users 列表是 admin 专属。
        没有这个轻量接口，运维就只能手敲客户 ID——选错客户等于把钱记到别人账上。
        """
        rows = await self._uow.users.list_all(
            filters={"role": "customer", "status": "enabled"},
            order_by="id",
            limit=limit,
        )
        return [CustomerOption(id=row.id, name=row.real_name or row.username) for row in rows]

    async def list_users(
        self,
        pagination: PaginationParams,
        *,
        role: str | None = None,
        status: str | None = None,
        org_id: int | None = None,
        keyword: str | None = None,
    ) -> Page[UserOut]:
        """分页查询用户。keyword 匹配登录名/姓名/手机号，过滤下推到 SQL。"""
        items, total = await self._uow.users.paginate(
            filters={"role": role, "status": status, "org_id": org_id},
            keyword=keyword,
            offset=pagination.offset,
            limit=pagination.limit,
        )
        return Page(
            items=[UserOut.model_validate(item) for item in items],
            total=total,
            page=pagination.page,
            page_size=pagination.page_size,
        )

    async def get_user(self, user_id: int) -> UserOut:
        user = await self._uow.users.get_or_raise(user_id, "用户")
        return UserOut.model_validate(user)

    async def create_user(self, payload: UserCreate) -> UserOut:
        if await self._uow.users.exists(username=payload.username):
            raise ConflictError("用户名已存在")
        await assert_org_exists(self._uow, payload.org_id)
        user = await self._uow.users.add(
            User(
                username=payload.username,
                password_hash=make_password_hash(payload.password),
                real_name=payload.real_name,
                role=payload.role,
                org_id=payload.org_id,
                phone=payload.phone,
                status=payload.status,
            )
        )
        # 后台建客户同样要带钱包：提交任务即扣款走的是余额，没有户就等于第一单必然失败
        if payload.role == "customer":
            await self._uow.wallets.open_for_customer(user.id)
        await self._uow.commit()
        return UserOut.model_validate(user)

    async def update_user(self, user_id: int, payload: UserUpdate) -> UserOut:
        user = await self._uow.users.get_or_raise(user_id, "用户")
        # exclude_unset：只覆盖前端实际提交的字段，避免 None 覆盖有效值
        changes = payload.model_dump(exclude_unset=True)
        # 传了 org_id 就必须查得到档案；None 是"移出机构"，合法，不校验
        if "org_id" in changes:
            await assert_org_exists(self._uow, changes["org_id"])
        for field, value in changes.items():
            setattr(user, field, value)
        # 角色改成客户时补开户（余额 0）：不补的话这个客户第一次提交任务就要靠
        # 读路径的懒开户兜底，而那条路径没有和建号共享事务，并发下更容易撞唯一键。
        if (
            changes.get("role") == "customer"
            and await self._uow.wallets.get_by_customer(user_id) is None
        ):
            await self._uow.wallets.open_for_customer(user_id)
        await self._uow.commit()
        return UserOut.model_validate(user)

    async def delete_user(self, user_id: int) -> None:
        user = await self._uow.users.get_or_raise(user_id, "用户")
        # 外键按"数据能不能跟着走"分三种：聊天记录 CASCADE、告警处理人 SET NULL，
        # 而任务与订单是计费事实来源，库里就是 RESTRICT。这里提前查数量，
        # 让接口说清"是谁挡住了删除"，而不是抛一句全局的"存在关联引用"。
        jobs = await self._uow.jobs.count(customer_id=user_id)
        orders = await self._uow.billing_orders.count(customer_id=user_id)
        if jobs or orders:
            raise ConflictError(
                f"该用户下有 {jobs} 个任务、{orders} 笔订单，用量与账单需保留，不能删除；"
                "如需停用请把状态改为 disabled"
            )
        # 钱包外键也是 RESTRICT，所以空户要跟着一起删；有钱或有过流水就不许删——
        # 充值记录是资金凭证，删掉用户等于把凭证销毁了。
        wallet = await self._uow.wallets.get_by_customer(user_id)
        if wallet is not None:
            if wallet.balance != 0 or await self._uow.wallet_txns.count(wallet_id=wallet.id):
                raise ConflictError(
                    f"该客户钱包仍有余额 ¥{wallet.balance} 或充值/扣款流水，不能删除；"
                    "请把状态改为 disabled 以保留账务记录"
                )
            await self._uow.wallets.delete(wallet)
        await self._uow.users.delete(user)
        await self._uow.commit()


async def ensure_customer(uow: UnitOfWork, customer_id: int) -> None:
    """下单 / 提交任务前校验：客户必须存在、角色为 customer 且处于启用状态。

    做成模块级函数而不是 UserService 方法，是因为 BillingService 与
    ComputeJobService 都要用它，而 Service 之间不应互相持有依赖。
    """
    user = await uow.users.get(customer_id)
    if user is None or user.role != "customer":
        raise NotFoundError("客户", customer_id)
    if user.status != "enabled":
        raise ConflictError("客户已停用，无法下单或提交任务")
