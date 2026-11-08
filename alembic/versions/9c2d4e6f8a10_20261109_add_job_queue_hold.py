"""add explicit job queue hold

Revision ID: 9c2d4e6f8a10
Revises: f3a1b7c92026
Create Date: 2026-11-09 00:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9c2d4e6f8a10"
down_revision: str | None = "f3a1b7c92026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "t_compute_job",
        sa.Column(
            "queue_hold",
            sa.Boolean(),
            server_default="0",
            nullable=False,
            comment="是否暂停调度；true 时保持 queued 且调度器必须跳过",
        ),
    )
    op.add_column(
        "t_compute_job",
        sa.Column(
            "queue_hold_reason",
            sa.String(length=255),
            nullable=True,
            comment="暂停调度原因",
        ),
    )
    op.add_column(
        "t_compute_job",
        sa.Column("queued_by", sa.BigInteger(), nullable=True, comment="执行暂停排队的用户 ID"),
    )
    op.add_column(
        "t_compute_job",
        sa.Column("queued_at", sa.DateTime(), nullable=True, comment="最近一次暂停排队时间"),
    )
    op.add_column(
        "t_compute_job",
        sa.Column(
            "accumulated_run_seconds",
            sa.Integer(),
            server_default="0",
            nullable=False,
            comment="暂停前累计已运行秒数",
        ),
    )
    op.create_foreign_key(
        "fk_compute_job_queued_by_user",
        "t_compute_job",
        "t_user",
        ["queued_by"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_compute_job_queued_by_user",
        "t_compute_job",
        type_="foreignkey",
    )
    op.drop_column("t_compute_job", "accumulated_run_seconds")
    op.drop_column("t_compute_job", "queued_at")
    op.drop_column("t_compute_job", "queued_by")
    op.drop_column("t_compute_job", "queue_hold_reason")
    op.drop_column("t_compute_job", "queue_hold")
