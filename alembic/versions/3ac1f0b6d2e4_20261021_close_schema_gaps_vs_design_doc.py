"""close schema gaps against design doc 4.5 / 4.6 / 4.8

Revision ID: 3ac1f0b6d2e4
Revises: f205248b7002
Create Date: 2026-10-21 18:10:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3ac1f0b6d2e4"
down_revision: str | None = "f205248b7002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ORDER_TABLE = "t_billing_order"
_JOB_FK_CONSTRAINT = "fk_order_job"


def _fk_name(bind, table: str, column: str) -> str | None:
    """查外键的真实约束名。

    MySQL 把匿名外键自动命名成 t_xxx_ibfk_N，编号取决于建表时的声明顺序，
    跨环境不稳定，所以按「表 + 列」反查而不是写死。
    """
    row = bind.execute(
        sa.text(
            "SELECT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t "
            "AND COLUMN_NAME = :c AND REFERENCED_TABLE_NAME IS NOT NULL LIMIT 1"
        ),
        {"t": table, "c": column},
    ).first()
    return row[0] if row else None


def upgrade() -> None:
    bind = op.get_bind()

    # 4.8 t_alert：文档要求 created_at
    op.add_column(
        "t_alert",
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("now()"),
            nullable=False,
            comment="创建时间",
        ),
    )

    # 4.5 t_energy_metric：文档的入库时间列叫 create_time。只改名，既有的 updated_at 额外列保留不删。
    # 必须显式重传 server_default：MySQL 的 CHANGE COLUMN 会整列重建，不带默认值会静默丢掉
    # DEFAULT (now())，而该列 NOT NULL，之后的能效上报插入就会直接失败。
    op.alter_column(
        "t_energy_metric",
        "created_at",
        existing_type=sa.DateTime(),
        new_column_name="create_time",
        server_default=sa.text("now()"),
        existing_comment="创建时间",
        comment="入库时间",
        existing_nullable=False,
    )

    # 4.6 t_billing_order.job_id：文档要求 NOT NULL。现存订单已确认无 NULL，可直接收紧
    legacy_fk = _fk_name(bind, _ORDER_TABLE, "job_id")
    if legacy_fk:
        op.drop_constraint(legacy_fk, _ORDER_TABLE, type_="foreignkey")
    op.alter_column(
        _ORDER_TABLE,
        "job_id",
        existing_type=sa.BigInteger(),
        nullable=False,
        existing_comment="关联任务 ID",
        comment="关联任务 ID",
    )
    # 旧约束删除后列上不再有保障索引；账单查询按 job_id 批量反查任务，补一个具名索引
    op.create_index("idx_order_job", _ORDER_TABLE, ["job_id"], unique=False)
    op.create_foreign_key(
        _JOB_FK_CONSTRAINT,
        _ORDER_TABLE,
        "t_compute_job",
        ["job_id"],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(_JOB_FK_CONSTRAINT, _ORDER_TABLE, type_="foreignkey")
    op.drop_index("idx_order_job", table_name=_ORDER_TABLE)
    op.alter_column(
        _ORDER_TABLE,
        "job_id",
        existing_type=sa.BigInteger(),
        nullable=True,
        comment="关联任务 ID",
        existing_nullable=False,
    )
    op.create_foreign_key(
        None, _ORDER_TABLE, "t_compute_job", ["job_id"], ["id"], ondelete="SET NULL"
    )

    op.alter_column(
        "t_energy_metric",
        "create_time",
        existing_type=sa.DateTime(),
        new_column_name="created_at",
        server_default=sa.text("now()"),
        existing_comment="入库时间",
        comment="创建时间",
        existing_nullable=False,
    )

    op.drop_column("t_alert", "created_at")
