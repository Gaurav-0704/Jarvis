"""One active Personal CEO run per task; owner time zone (#51 follow-ups).

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "task_runs",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_task_runs"),
        sa.Column(
            "owner_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id", ondelete="CASCADE", name="fk_task_runs_owner_id_users"
            ),
            nullable=False,
        ),
        sa.Column(
            "task_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "tasks.id", ondelete="CASCADE", name="fk_task_runs_task_id_tasks"
            ),
            nullable=False,
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default="running"),
        sa.Column(
            "rerun", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("passes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('running', 'done', 'failed')",
            name="ck_task_runs_status_valid",
        ),
    )
    op.create_index("ix_task_runs_owner_id", "task_runs", ["owner_id"])
    op.create_index("ix_task_runs_status", "task_runs", ["status"])
    op.create_index(
        "uq_task_runs_one_running",
        "task_runs",
        ["task_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.add_column(
        "settings",
        sa.Column(
            "time_zone",
            sa.String(64),
            nullable=False,
            server_default="America/New_York",
        ),
    )


def downgrade() -> None:
    op.drop_column("settings", "time_zone")
    op.drop_table("task_runs")
