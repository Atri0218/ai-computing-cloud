"""widen kb_eval_run.report to LONGTEXT

Revision ID: c4f8a1d7b2e5
Revises: b7e21c4a9d63
Create Date: 2026-11-01 20:20:11.402731

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "c4f8a1d7b2e5"
down_revision: str | None = "b7e21c4a9d63"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 逐题证据改成存 max(K, 扫描 K) 条并带片段全文之后，30 题那一份 Markdown 报表实测 126 KB，
    # 而 MySQL 的 TEXT 上限是 65535 **字节**——收尾写库直接 1406 Data too long，整轮跑批的
    # 指标与报表都落不进去。LONGTEXT 才是"报表全文"该用的类型。
    op.alter_column(
        "t_kb_eval_run",
        "report",
        existing_type=sa.Text(),
        type_=mysql.LONGTEXT(),
        existing_nullable=True,
        comment="Markdown 报表全文",
    )


def downgrade() -> None:
    # 收回 TEXT：库里已有超过 64 KB 的报表时，MySQL 会把尾部截断（严格模式下则直接报错）。
    # 报表随时能由逐题结果重渲染，所以这点丢失可以接受，但它不是无损操作。
    op.alter_column(
        "t_kb_eval_run",
        "report",
        existing_type=mysql.LONGTEXT(),
        type_=sa.Text(),
        existing_nullable=True,
        comment="Markdown 报表全文",
    )
