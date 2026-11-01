"""角色权限矩阵：码表、默认授权与查库鉴权。

这张矩阵原来只有 ``app/api/deps.py`` 里的一份代码常量。常量有一份改不动的毛病：
运维想让调度员多一个码，得改代码、重启、重跑前端镜像——而前端那份镜像
（``frontend/src/stores/user.js``）和矩阵页（``RoleView.vue``）都是手抄的，
三处靠注释维持一致。搬进 ``t_role_permission`` 之后，码→角色的对应关系成了一条
可以在页面上勾选、立即生效的数据，前端改为读后端下发的 ``permissions``。

有两件事仍然留在代码里，因为它们不是"配置"而是"事实"：

1. **有哪些权限码**（``DEFAULT_PERMISSION_ROLES`` 的键、``PERMISSION_LABELS``）。
   每个码都对应真实的接口声明，凭空多出一个码没有任何接口会认它，页面上勾了也是
   404/403 的困惑；少一个码则意味着有接口不再受控。所以写接口只接受这里登记过的码。
2. **有哪四种角色**（``app/schemas/user.py`` 的 ``Role``）。角色是 t_user.role 的取值，
   新增角色是一次模型变更，不该由一次勾选顺手造出来。
"""

from __future__ import annotations

from collections.abc import Iterable

from app.db.uow import UnitOfWork
from app.exceptions import BusinessValidationError, NotFoundError
from app.schemas.rbac import PermissionCatalogItem, PermissionMatrixOut, RolePermissionsOut
from app.schemas.user import ROLES

# 角色 -> 权限码的默认矩阵（同时也是 t_role_permission 的播种源与未播种时的兜底）。
# 每条形如"这个码给了哪几个角色"，逐条都有理由，改动前请先读注释。
# 角色集严格取自设计文档 4.1：admin 平台管理员 / operator 运维 / scheduler 调度员 / customer 客户
DEFAULT_PERMISSION_ROLES: dict[str, tuple[str, ...]] = {
    "device:view": ("admin", "operator", "scheduler"),
    "device:manage": ("admin", "operator"),
    # 客户也放开读侧：提交任务要能挑池、看到余量，不然只能接受"后端替我选了一个池"。
    # 只放读不放写——建池/改池/配额仍是 pool:manage；池的读接口回的是总量与占用，
    # 不含客户身份，所以看不到别人的账单或配额明细。
    "pool:view": ("admin", "operator", "scheduler", "customer"),
    "pool:manage": ("admin", "operator"),
    "job:submit": ("admin", "scheduler", "customer"),
    "job:view": ("admin", "operator", "scheduler", "customer"),
    "job:manage": ("admin", "operator", "scheduler"),
    "energy:view": ("admin", "operator"),
    "energy:manage": ("admin",),
    "billing:view": ("admin", "operator", "customer"),
    "billing:manage": ("admin", "operator"),
    # 动自己的钱（充值、拿余额付单）：客户本人 + 后台运营角色。
    # 单独一个码而不是复用 billing:manage，是为了让"客户能付自己的单"这件事
    # 不需要把 billing:manage 放开到 customer——那个码还能改价、置结算。
    # scheduler 不在名单里：调度员管算力不管资金。
    "billing:pay": ("admin", "operator", "customer"),
    "alert:view": ("admin", "operator", "scheduler"),
    "alert:handle": ("admin", "operator"),
    # 报障工单：全角色可读自己的/待办的。不复用 alert:view —— 那个码管的是告警台账，
    # 里面是别人设备的信息，客户不该看到；但客户必须能把故障报进来、查到自己报过什么。
    # 分诊动作（转告警/驳回）仍走 alert:handle，所以调度员只进得来、改不了。
    "alert:report": ("admin", "operator", "scheduler", "customer"),
    "system:user:manage": ("admin",),
    # 客户下拉（仅 id + 展示名）：建单、配额分配、代客提交任务都要用，
    # 比整表 /users（含手机号等 PII）窄得多，所以单独一个码，不跟着 system:user:manage 收紧到 admin
    "customer:read": ("admin", "operator", "scheduler"),
    "dashboard:view": ("admin", "operator", "scheduler", "customer"),
    # 知识库：内部运维/调度角色才能查。/kb/search 会把原文片段整段返回，
    # 客户只需要答案，不需要浏览语料本身，所以这个码不跟着 chat 一起放开。
    "kb:view": ("admin", "operator", "scheduler"),
    "kb:manage": ("admin", "operator"),
    # 对话助手：全角色开放，含 customer。放开的依据是语料本身已经全部可公开
    # （data/kb/智算云平台知识库.md），而不是靠提示词拦客户该看什么。
    # 换语料时必须重新评估这一行：往库里灌一份内部资料，就等于把它发给了客户。
    "chat:use": ("admin", "operator", "scheduler", "customer"),
}

# 权限码中文名，供矩阵页与提示文案使用。分组的模块名与侧边菜单的分组名一致，
# 这样"在页面上勾的那一格"和"菜单里的那一项"说的是同一件事。
PERMISSION_LABELS: dict[str, str] = {
    "device:view": "查看设备",
    "device:manage": "维护设备",
    "pool:view": "查看资源池",
    "pool:manage": "维护资源池",
    "job:view": "查看任务",
    "job:submit": "提交任务",
    "job:manage": "流转任务状态",
    "energy:view": "查看能效",
    "energy:manage": "维护能效",
    "billing:view": "查看账单",
    "billing:manage": "维护订单",
    "billing:pay": "钱包充值与自助支付",
    "alert:view": "查看告警",
    "alert:handle": "处理告警",
    "alert:report": "报障工单与分诊",
    "system:user:manage": "用户管理",
    "customer:read": "读取客户选项",
    "dashboard:view": "运营看板",
    "kb:view": "查看知识库",
    "kb:manage": "知识库入库与评估跑批",
    "chat:use": "对话助手",
}

# 分组名按码前缀取，与 SideMenu 的菜单分组对齐
PERMISSION_MODULES: dict[str, str] = {
    "device": "设备管理",
    "pool": "资源池",
    "job": "任务调度",
    "energy": "绿色能效",
    "billing": "计费中心",
    "alert": "运行告警",
    "system": "系统管理",
    "customer": "客户中心",
    "dashboard": "运营看板",
    "kb": "知识库管理",
    "chat": "智能助手",
}

ROLE_LABELS: dict[str, str] = {
    "admin": "平台管理员",
    "operator": "运维工程师",
    "scheduler": "调度员",
    "customer": "客户",
}

# 不许从 admin 摘掉的码。只放这一个：它既是唯一的用户管理入口，也是这张矩阵自己的
# 写入口（两个接口都挂在它下面）。摘掉它 = 没有任何角色还能改矩阵，只能连数据库救。
# 其余码摘错了都能在这里改回来，所以不需要额外的保护——包括把 kb:view 从所有角色
# 上摘掉这种看起来很难受、但管理员自己就能撤销的操作。
PROTECTED_ADMIN_CODES: frozenset[str] = frozenset({"system:user:manage"})


def default_roles_for(code: str) -> tuple[str, ...]:
    """代码默认的授权角色（未播种时的兜底，也是迁移与种子的依据）。"""
    return DEFAULT_PERMISSION_ROLES.get(code, ())


def catalog_items() -> list[PermissionCatalogItem]:
    """码表：按模块分组顺序 + 组内码名排序，矩阵页的行序与这里一致。"""
    ordered = sorted(
        DEFAULT_PERMISSION_ROLES,
        key=lambda code: (_module_of(code), code),
    )
    return [
        PermissionCatalogItem(code=code, label=PERMISSION_LABELS[code], module=_module_of(code))
        for code in ordered
    ]


def _module_of(code: str) -> str:
    return PERMISSION_MODULES.get(code.split(":", 1)[0], "其他")


class RbacService:
    """权限矩阵的读写。读侧被鉴权依赖逐请求调用，所以只做一条整表 SELECT。"""

    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    # ------------------------------ 读 ------------------------------
    async def matrix(self) -> dict[str, tuple[str, ...]]:
        """码 -> 角色。库里一行都没有时回代码默认值。

        为什么兜底而不是报错：``t_role_permission`` 是新表，迁移没跑到的环境、
        只建表没播种的测试库都会遇到空表。空表按"谁都没权限"解释，症状是整个平台
        403——看起来像鉴权坏了，实际上是没播种。按默认矩阵解释则与改动前的行为逐字一致。
        """
        rows = await self._uow.role_permissions.list_pairs()
        if not rows:
            return dict(DEFAULT_PERMISSION_ROLES)
        grouped: dict[str, list[str]] = {}
        for code, role in rows:
            grouped.setdefault(code, []).append(role)
        return {code: tuple(roles) for code, roles in grouped.items()}

    async def roles_for(self, codes: Iterable[str]) -> set[str]:
        """这些权限码并集下的角色集合，供 ``require_permissions`` 判断。"""
        matrix = await self.matrix()
        allowed: set[str] = set()
        for code in codes:
            allowed.update(matrix.get(code, ()))
        return allowed

    async def permissions_of(self, role: str) -> list[str]:
        """某角色当前能用的码（登录后下发给前端，菜单与路由守卫按它走）。"""
        matrix = await self.matrix()
        return sorted(code for code, roles in matrix.items() if role in roles)

    async def get_matrix(self) -> PermissionMatrixOut:
        """矩阵页的整份数据：码表 + 每个角色的勾选 + 这份矩阵是从哪来的。"""
        matrix = await self.matrix()
        rows = await self._uow.role_permissions.list_pairs()
        items = catalog_items()
        return PermissionMatrixOut(
            permissions=items,
            modules=list(dict.fromkeys(item.module for item in items)),
            roles=[
                RolePermissionsOut(
                    role=role, label=ROLE_LABELS[role], codes=self._codes_of(role, matrix)
                )
                for role in ROLES
            ],
            protected_codes=sorted(PROTECTED_ADMIN_CODES),
            seeded=bool(rows),
        )

    # ------------------------------ 写 ------------------------------
    async def replace_role_permissions(self, role: str, codes: list[str]) -> RolePermissionsOut:
        """整体替换某角色的权限码（不是增量）：矩阵页提交的是一列勾选的最终状态。"""
        if role not in ROLES:
            raise NotFoundError("角色")
        unknown = [code for code in codes if code not in DEFAULT_PERMISSION_ROLES]
        if unknown:
            raise BusinessValidationError(
                f"权限码未登记：{'、'.join(unknown)}。码表由代码维护，新增接口能力时才应加码"
            )
        if role == "admin" and PROTECTED_ADMIN_CODES - set(codes):
            missing = "、".join(sorted(PROTECTED_ADMIN_CODES - set(codes)))
            raise BusinessValidationError(
                f"平台管理员必须保留 {missing}：它是用户管理与本矩阵唯一的写入口，"
                "摘掉之后没有任何角色能再改回来"
            )

        # 表还是空的（迁移没播种、或新库只建了表）：先把默认矩阵铺满，再改这一个角色。
        # 少了这一步，"改一个角色"会写成"库里只有这一个角色的行"，
        # 而读侧的空表兜底从此失效，其余三个角色一起变成 403。
        if not await self._uow.role_permissions.list_pairs():
            for seed_role in ROLES:
                seed_codes = [
                    code for code, roles in DEFAULT_PERMISSION_ROLES.items() if seed_role in roles
                ]
                await self._uow.role_permissions.grant(seed_role, seed_codes)

        await self._uow.role_permissions.delete_role(role)
        if codes:
            await self._uow.role_permissions.grant(role, codes)
        await self._uow.commit()
        return RolePermissionsOut(role=role, label=ROLE_LABELS[role], codes=sorted(set(codes)))

    @staticmethod
    def _codes_of(role: str, matrix: dict[str, tuple[str, ...]]) -> list[str]:
        return sorted(code for code, roles in matrix.items() if role in roles)
