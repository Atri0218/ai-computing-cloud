"""资源池客户配额模型 -> t_pool_quota。"""

from __future__ import annotations

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class PoolQuota(Base, TimestampMixin):
    """某客户在某资源池的算力上限（配额）。

    语义是"上限"而不是"预留"：池的 total/used 仍只由任务驱动，配额只回答
    "这个客户在这个池里最多能同时占多少卡"。所以本表不存 used_* 字段——
    存计数器就得在每个任务状态流转处配对加减，漏一次就永久漂移；
    这正是改造前 ``allocate_quota`` 直接改 ``t_resource_pool.used_gpu`` 留下的坑
    （配额那份占用没有任何地方会归还，任务提交时还会再扣一次）。
    已用量一律从 ``t_compute_job`` 实时聚合，见 PoolQuotaRepository。

    唯一键 (pool_id, customer_id)：一个客户在一个池里只能有一条配额，
    要改额度走 PATCH，而不是再分配一次（重复分配会让"上限"变成两行相加，
    额度被悄悄放大）。
    """

    __tablename__ = "t_pool_quota"
    __table_args__ = (
        UniqueConstraint("pool_id", "customer_id", name="uq_pool_quota_pool_customer"),
        Index("idx_pool_quota_customer", "customer_id"),
        {"comment": "资源池客户配额表"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    pool_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_resource_pool.id", ondelete="CASCADE"),
        nullable=False,
        comment="资源池 ID",
    )
    customer_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("t_user.id", ondelete="RESTRICT"),
        nullable=False,
        comment="客户 ID",
    )
    gpu_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="GPU 上限（卡）"
    )
    cpu_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, comment="CPU 上限（核）"
    )
    note: Mapped[str | None] = mapped_column(String(255), comment="备注")
    # 谁分的：配额影响到客户能不能跑任务，出事要能追到人。
    # 删用户不能连带删配额（额度本身仍有效），所以 SET NULL 而不是 CASCADE。
    created_by: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "t_user.id",
            name="fk_pool_quota_created_by_user",
            ondelete="SET NULL",
        ),
        comment="分配人（用户 ID）",
    )
