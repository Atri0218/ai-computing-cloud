"""add agent prompt version

Revision ID: d1f4a6b8e032
Revises: b8e3f5a7c921
Create Date: 2026-11-09 01:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d1f4a6b8e032"
down_revision: str | None = "b8e3f5a7c921"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "t_agent_config",
        sa.Column(
            "prompt_version",
            sa.Integer(),
            server_default="1",
            nullable=False,
            comment="内置提示词版本；升级时用于安全替换过期的默认提示词",
        ),
    )


def downgrade() -> None:
    op.drop_column("t_agent_config", "prompt_version")
