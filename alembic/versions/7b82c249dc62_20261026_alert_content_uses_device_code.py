"""alert content uses device code

Revision ID: 7b82c249dc62
Revises: 4f9de571e9b0
Create Date: 2026-10-26 14:38:03.052954

"""

from collections.abc import Sequence

from alembic import op

revision: str = "7b82c249dc62"
down_revision: str | None = "4f9de571e9b0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """把告警内容里的"设备 #7"换成"设备 SRV-A01"。

    列表那一列已经跨表补出编码了，内容文案却还写着 t_alert.device_id 的原值——
    运营拿编码找人，内部 id 对他们是噪声。种子脚本同步改成写编码（见
    scripts/seed_demo.py），这里只处理已经灌进库的历史行。
    """
    op.execute(
        """
        UPDATE t_alert a
          JOIN t_device d ON d.id = a.device_id
           SET a.content = REPLACE(a.content, CONCAT('#', a.device_id), d.device_code)
         WHERE a.content LIKE CONCAT('%#', a.device_id, ' %')
        """
    )


def downgrade() -> None:
    """反向替换回"设备 #id"。设备编码在中途被改过就匹配不上，按行无害跳过。"""
    op.execute(
        """
        UPDATE t_alert a
          JOIN t_device d ON d.id = a.device_id
           SET a.content = REPLACE(a.content, d.device_code, CONCAT('#', a.device_id))
         WHERE a.content LIKE CONCAT('%', d.device_code, ' %')
        """
    )
