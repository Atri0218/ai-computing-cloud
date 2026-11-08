"""guard held jobs from legacy scheduler dispatch

Revision ID: b8e3f5a7c921
Revises: 9c2d4e6f8a10
Create Date: 2026-11-09 00:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "b8e3f5a7c921"
down_revision: str | None = "9c2d4e6f8a10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 旧版本进程不读取 queue_hold。数据库守卫保证即使绕过程序直接置 running，
    # 暂停任务也不会被旧调度器起调；新版本恢复时会在同一 UPDATE 中先清除 hold。
    op.execute(
        """
        CREATE TRIGGER trg_compute_job_queue_hold_guard
        BEFORE UPDATE ON t_compute_job
        FOR EACH ROW
        BEGIN
            IF NEW.queue_hold = 1 AND NEW.status = 'running' THEN
                SET NEW.status = 'queued';
                SET NEW.start_time = NULL;
            END IF;
        END
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_compute_job_queue_hold_guard")
