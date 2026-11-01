"""SQLAlchemy 声明式基类与公共 Mixin。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, Numeric, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """所有模型的基类。

    type_annotation_map 把 Decimal 统一映射为 Numeric(18, 4)：
    能耗、金额、单价等字段一旦用 Float 存储会产生累计误差，必须在类型层面杜绝。
    """

    type_annotation_map = {Decimal: Numeric(precision=18, scale=4)}


class TimestampMixin:
    """创建/更新时间。由数据库时钟生成（server_default），避免应用服务器时钟漂移。"""

    created_at: Mapped[datetime] = mapped_column(
        # 不使用 timezone=True：MySQL 的 DATETIME 不带时区，跨库可移植性更好
        DateTime,
        server_default=func.now(),
        nullable=False,
        comment="创建时间",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
        comment="更新时间",
    )
