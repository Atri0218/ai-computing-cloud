"""资源池模型 -> t_resource_pool。"""

from __future__ import annotations

from sqlalchemy import BigInteger, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class ResourcePool(Base, TimestampMixin):
    """算力资源池：把分散设备池化为可调度单位，记录 GPU/CPU 总量与占用量。

    不声明 jobs 关系：任务侧已经有 ``job.pool``（队列视图要展示池名），反向再挂一条
    就等于把同一份数据声明两遍，而且它没有任何读取方——
    ``ResourcePoolOut`` 不出任务列表，Service 也不碰 ``pool.jobs``。
    一旦带上 ``lazy="selectin"``，每次资源池列表/详情都会额外捞一遍任务表。
    """

    __tablename__ = "t_resource_pool"
    __table_args__ = (
        Index("idx_pool_type_status", "pool_type", "status"),
        {"comment": "资源池表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    pool_code: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, comment="资源池编码"
    )
    pool_name: Mapped[str] = mapped_column(String(128), nullable=False, comment="资源池名称")
    pool_type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="类型: gpu GPU池/cpu CPU池/hybrid 混合池"
    )
    total_gpu: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="GPU 总量")
    used_gpu: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="GPU 已用")
    total_cpu: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="CPU 总量(核)"
    )
    used_cpu: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="CPU 已用(核)"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", comment="状态: active 启用/disabled 停用"
    )
