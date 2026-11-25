"""Job queue, daily checklist, and the owner's Daily thread (#55).

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _owner(table: str) -> sa.Column[object]:
    return sa.Column(
        "owner_id",
        UUID(as_uuid=True),
        sa.ForeignKey(
            "users.id", ondelete="CASCADE", name=f"fk_{table}_owner_id_users"
        ),
        nullable=False,
    )


def _created() -> sa.Column[object]:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    )


def upgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_jobs"),
        _owner("jobs"),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("key", sa.String(80), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column(
            "run_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(80)),
        sa.Column("outcome", sa.String(32)),
        _created(),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "kind IN ('checklist', 'morning_brief', 'nudge', 'evening_wrap_up')",
            name="ck_jobs_kind_valid",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'skipped', 'dead')",
            name="ck_jobs_status_valid",
        ),
        sa.UniqueConstraint("owner_id", "kind", "key", name="uq_jobs_owner_kind_key"),
    )
    op.create_index("ix_jobs_owner_id", "jobs", ["owner_id"])
    op.create_index("ix_jobs_status_run_at", "jobs", ["status", "run_at"])
    op.create_table(
        "checklist_items",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_checklist_items"),
        _owner("checklist_items"),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("ref", sa.String(80), nullable=False),
        sa.Column("section", sa.String(16), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        _created(),
        sa.CheckConstraint(
            "section IN ('overdue', 'today', 'soon', 'open', 'date')",
            name="ck_checklist_items_section_valid",
        ),
        sa.UniqueConstraint(
            "owner_id", "day", "ref", name="uq_checklist_owner_day_ref"
        ),
    )
    op.create_index("ix_checklist_items_owner_id", "checklist_items", ["owner_id"])
    op.create_index("ix_checklist_owner_day", "checklist_items", ["owner_id", "day"])
    op.add_column(
        "settings",
        sa.Column(
            "daily_task_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "tasks.id", ondelete="SET NULL", name="fk_settings_daily_task_id_tasks"
            ),
        ),
    )


def downgrade() -> None:
    op.drop_column("settings", "daily_task_id")
    op.drop_table("checklist_items")
    op.drop_table("jobs")
