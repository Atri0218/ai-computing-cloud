"""公共 Schema：统一基类、分页信封、鉴权相关模型。"""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

DataT = TypeVar("DataT")


class AppBaseModel(BaseModel):
    """所有 Schema 的基类。

    - str_strip_whitespace：表单输入前后空格一律裁剪，避免“重复编码”类脏数据；
    - populate_by_name：允许用别名（如 camelCase）入参，兼容前端字段风格。
    """

    model_config = ConfigDict(str_strip_whitespace=True, populate_by_name=True)


class ORMModel(AppBaseModel):
    """出参基类：from_attributes 打开后可直接从 SQLAlchemy 实体转换。"""

    model_config = ConfigDict(from_attributes=True, str_strip_whitespace=True)


class Page(AppBaseModel, Generic[DataT]):
    """分页信封。前端表格组件统一消费 items/total/page/page_size。"""

    items: list[DataT] = Field(default_factory=list, description="当前页数据")
    total: int = Field(0, description="总条数")
    page: int = Field(1, description="当前页码")
    page_size: int = Field(20, description="每页条数")


class LoginIn(AppBaseModel):
    username: str = Field(min_length=3, max_length=64, description="登录名")
    password: str = Field(min_length=6, max_length=128, description="密码")


class RefreshIn(AppBaseModel):
    refresh_token: str = Field(description="刷新令牌")


class TokenOut(ORMModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="access token 有效期（秒）")
