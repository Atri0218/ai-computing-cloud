"""算力设备模型 -> t_device。"""

from __future__ import annotations

from sqlalchemy import BigInteger, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class Device(Base, TimestampMixin):
    """GPU/CPU 服务器等算力设备，是纳管与监控的核心实体。

    不声明 metrics / alerts 关系：这两张子表的 FK 在数据库侧就是
    ``ON DELETE CASCADE``（见 alembic 初始迁移），删除设备时由 MySQL 级联清理。
    ORM 关系一旦带 ``lazy="selectin"``，每次设备列表都会把所有历史指标行拉进内存，
    而没有任何出参用到它们。
    """

    __tablename__ = "t_device"
    __table_args__ = (
        Index("idx_device_rack", "rack_id"),
        Index("idx_device_type_status", "device_type", "status"),
        {"comment": "算力设备表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    device_code: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, comment="设备编码"
    )
    device_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        comment="类型: server 服务器/gpu GPU 卡/storage 存储/network 网络",
    )
    model: Mapped[str | None] = mapped_column(String(128), comment="设备型号")
    rack_id: Mapped[str | None] = mapped_column(String(32), comment="所属机柜编号")
    cpu_cores: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="CPU 核数")
    memory_gb: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="内存 GB")
    gpu_model: Mapped[str | None] = mapped_column(String(128), comment="GPU 型号")
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="idle",
        comment="状态: idle 空闲/running 运行/fault 故障/maintenance 维护",
    )
