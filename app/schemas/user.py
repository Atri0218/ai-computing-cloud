"""用户 Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, get_args

from pydantic import Field, ValidationInfo, field_validator

from app.schemas.common import AppBaseModel, ORMModel

# 枚举取值以 Literal 为唯一来源，Create / Update / 查询参数三处自动生效；
# 元组反推自 Literal，供文案与既有调用方复用。
# 角色取值严格对齐设计文档 4.1：admin 平台管理员 / operator 运维 / scheduler 调度员 / customer 客户
Role = Literal["admin", "operator", "scheduler", "customer"]
# 取值对齐设计文档 4.1：1 启用 / 0 禁用
UserStatus = Literal["enabled", "disabled"]

ROLES: tuple[str, ...] = get_args(Role)
USER_STATUSES: tuple[str, ...] = get_args(UserStatus)


def _check_phone(value: str | None) -> str | None:
    """手机号校验：模块级函数，登录注册与后台开户共用同一套规则。"""
    if value is None:
        return None
    if not value.isdigit() or len(value) != 11:
        raise ValueError("手机号必须是 11 位数字")
    return value


class UserBase(AppBaseModel):
    username: str = Field(min_length=3, max_length=64)
    real_name: str | None = Field(default=None, max_length=64)
    role: Role = Field(default="customer", description=f"角色：{'/'.join(ROLES)}")
    org_id: int | None = Field(default=None)
    phone: str | None = Field(default=None, max_length=20)
    status: UserStatus = Field(default="enabled", description="/".join(USER_STATUSES))

    @field_validator("phone")
    @classmethod
    def _check_phone(cls, value: str | None) -> str | None:
        return _check_phone(value)


class RegisterIn(AppBaseModel):
    """客户自助注册入参。

    安全红线：这里**没有** role / status 字段 —— 注册接口一律由服务端写死
    role=customer, status=enabled，从根上杜绝"注册即提权"。
    """

    username: str = Field(min_length=3, max_length=64, description="登录名")
    password: str = Field(min_length=8, max_length=64, description="密码，至少 8 位")
    confirm_password: str = Field(min_length=8, max_length=64, description="确认密码")
    real_name: str | None = Field(default=None, max_length=64, description="姓名 / 企业名称")
    phone: str | None = Field(default=None, max_length=20, description="手机号")

    @field_validator("confirm_password")
    @classmethod
    def _check_confirm(cls, value: str, info: ValidationInfo) -> str:
        if value != info.data.get("password"):
            raise ValueError("两次输入的密码不一致")
        return value

    @field_validator("phone")
    @classmethod
    def _check_phone(cls, value: str | None) -> str | None:
        return _check_phone(value)


class UserCreate(UserBase):
    password: str = Field(min_length=8, max_length=128, description="明文密码，入库前哈希")


class UserUpdate(AppBaseModel):
    """全可选更新：前端只传变更字段。

    改角色/改状态与开户同一套白名单：否则一条 PATCH 就能把用户改成字典外的权限串，
    而 ``require_permissions`` 是按字符串比对角色的，脏角色等于凭空造出一个新权限域。
    """

    real_name: str | None = None
    role: Role | None = None
    org_id: int | None = None
    phone: str | None = None
    status: UserStatus | None = None

    @field_validator("phone")
    @classmethod
    def _check_phone(cls, value: str | None) -> str | None:
        return _check_phone(value)


class UserOut(ORMModel):
    id: int
    username: str
    real_name: str | None
    role: str
    org_id: int | None
    phone: str | None
    status: str
    created_at: datetime


class MeOut(UserOut):
    """``GET /auth/me`` 的出参：用户信息 + 当前角色的权限码。

    权限码必须由后端下发。它原来是前端按角色硬编码的一份镜像（
    ``frontend/src/stores/user.js``），菜单、路由守卫、按钮显隐都读那份镜像；矩阵进库
    可编辑之后，镜像就成了"页面上改了、菜单没反应"的根源。

    ``default_factory`` 不是为了省代码：出参要从 ORM 实体 ``model_validate``，
    实体上没有 permissions 这个属性，字段必须有默认值才过得了那次校验。
    调用方随后用 model_copy 填真值，所以正常情况下客户端不会看到空数组。
    """

    permissions: list[str] = Field(default_factory=list, description="当前角色可用的权限码")


class CustomerOption(AppBaseModel):
    """客户下拉选项（id + 展示名），供建单/配额/账单筛选使用。"""

    id: int
    name: str = Field(description="展示名：real_name 优先，缺失时回落登录名")
