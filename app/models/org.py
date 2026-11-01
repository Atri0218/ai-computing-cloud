"""机构（客户单位 / 平台运营方）模型 -> t_org。"""

from __future__ import annotations

from sqlalchemy import BigInteger, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class Org(Base, TimestampMixin):
    """机构档案。设计文档 4.1 只在 t_user 上留了 org_id 列，本表补上"这个 ID 是谁"。

    ``t_user.org_id`` 故意不加数据库外键：加的那一刻存量行（演示库里所有人都挂在
    org_id=1 上）会指向不存在的机构，MySQL 直接 errno 1452 让迁移失败。机构存在性
    由服务层在写用户时校验，删除机构则用成员计数挡住，口径与结果都不变。
    """

    __tablename__ = "t_org"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    org_code: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, comment="机构编码，建后不可改"
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="机构名称")
    description: Mapped[str] = mapped_column(
        String(255), nullable=False, default="", comment="机构说明"
    )
