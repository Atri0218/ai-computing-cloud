"""add eval part-level gold keywords

Revision ID: b7e21c4a9d63
Revises: d2b4a7c91e58
Create Date: 2026-11-01 09:12:40.518372

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7e21c4a9d63"
down_revision: str | None = "d2b4a7c91e58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 只加两个可空 JSON 列：既有行留在 NULL 上，读它们的服务按"单部分题"处理，
    # 所以这次 downgrade 也只丢新写的分项定义，不动任何历史命中率。
    op.add_column(
        "t_kb_eval_case",
        sa.Column(
            "expect_parts",
            sa.JSON(),
            nullable=True,
            comment="分项判定关键词，多部分题才有；每项内任一命中算该项",
        ),
    )
    op.add_column(
        "t_kb_eval_run_item",
        sa.Column(
            "expect_parts",
            sa.JSON(),
            nullable=True,
            comment="分项判定关键词快照；单部分题为空",
        ),
    )


def downgrade() -> None:
    op.drop_column("t_kb_eval_run_item", "expect_parts")
    op.drop_column("t_kb_eval_case", "expect_parts")
