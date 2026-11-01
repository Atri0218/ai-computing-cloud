"""机构 Schema。"""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from app.schemas.common import AppBaseModel, ORMModel


class OrgCreate(AppBaseModel):
    org_code: str = Field(min_length=2, max_length=64, description="机构编码，建后不可改")
    name: str = Field(min_length=2, max_length=128, description="机构名称")
    description: str = Field(default="", max_length=255, description="机构说明")


class OrgUpdate(AppBaseModel):
    """编码是机构的自然键，PATCH 不开放改码：成员归属、外部引用都挂在它上面。"""

    name: str | None = Field(default=None, min_length=2, max_length=128)
    description: str | None = Field(default=None, max_length=255)


class OrgOut(ORMModel):
    id: int
    org_code: str
    name: str
    description: str
    member_count: int = Field(default=0, description="在册成员数，由 t_user 聚合而来")
    created_at: datetime
