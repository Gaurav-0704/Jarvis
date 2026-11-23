"""App shell tables: tasks, messages, approvals, decisions, calendar events.

Every table has owner_id (rule 10). Approvals are records only; nothing
executes them until the executor exists (Phase 3).

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _id() -> sa.Column[object]:
    return sa.Column("id", UUID(as_uuid=True), nullable=False)


def _owner(table: str) -> sa.Column[object]:
    return sa.Column(
        "owner_id",
        UUID(as_uuid=True),
        sa.ForeignKey(
            "users.id", ondelete="CASCADE", name=f"fk_{table}_owner_id_users"
        ),
        nullable=False,
    )


def _ts(
    name: str, *, nullable: bool = False, default: bool = True
) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default else None,
    )


def upgrade() -> None:
    op.create_table(
        "tasks",
        _id(),
        sa.PrimaryKeyConstraint("id", name="pk_tasks"),
        _owner("tasks"),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        _ts("created_at"),
        _ts("updated_at"),
        sa.CheckConstraint(
            "status IN ('open', 'done', 'cancelled')", name="ck_tasks_status_valid"
        ),
    )
    op.create_index("ix_tasks_owner_id", "tasks", ["owner_id"])
    op.create_index("ix_tasks_owner_created", "tasks", ["owner_id", "created_at"])

    op.create_table(
        "messages",
        _id(),
        sa.PrimaryKeyConstraint("id", name="pk_messages"),
        _owner("messages"),
        sa.Column(
            "task_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "tasks.id", ondelete="CASCADE", name="fk_messages_task_id_tasks"
            ),
        ),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        _ts("created_at"),
        sa.CheckConstraint(
            "role IN ('user', 'assistant', 'system')", name="ck_messages_role_valid"
        ),
    )
    op.create_index("ix_messages_owner_id", "messages", ["owner_id"])
    op.create_index(
        "ix_messages_owner_task_created",
        "messages",
        ["owner_id", "task_id", "created_at"],
    )

    op.create_table(
        "approvals",
        _id(),
        sa.PrimaryKeyConstraint("id", name="pk_approvals"),
        _owner("approvals"),
        sa.Column(
            "task_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "tasks.id", ondelete="SET NULL", name="fk_approvals_task_id_tasks"
            ),
        ),
        sa.Column("action", sa.String(200), nullable=False),
        sa.Column("target", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("risk", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        _ts("created_at"),
        _ts("expires_at", nullable=True, default=False),
        _ts("decided_at", nullable=True, default=False),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'expired')",
            name="ck_approvals_status_valid",
        ),
        sa.CheckConstraint(
            "risk IN ('low', 'medium', 'high')", name="ck_approvals_risk_valid"
        ),
    )
    op.create_index("ix_approvals_owner_id", "approvals", ["owner_id"])
    op.create_index(
        "ix_approvals_owner_created", "approvals", ["owner_id", "created_at"]
    )

    op.create_table(
        "decisions",
        _id(),
        sa.PrimaryKeyConstraint("id", name="pk_decisions"),
        _owner("decisions"),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("reasoning", sa.Text(), nullable=False),
        sa.Column("source_ref", sa.Text()),
        sa.Column(
            "approval_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "approvals.id",
                ondelete="SET NULL",
                name="fk_decisions_approval_id_approvals",
            ),
        ),
        _ts("created_at"),
    )
    op.create_index("ix_decisions_owner_id", "decisions", ["owner_id"])
    op.create_index(
        "ix_decisions_owner_created", "decisions", ["owner_id", "created_at"]
    )

    op.create_table(
        "calendar_events",
        _id(),
        sa.PrimaryKeyConstraint("id", name="pk_calendar_events"),
        _owner("calendar_events"),
        sa.Column("title", sa.String(200), nullable=False),
        _ts("starts_at", default=False),
        _ts("ends_at", default=False),
        sa.Column("location", sa.String(300)),
        sa.Column("status", sa.String(16), nullable=False, server_default="proposed"),
        sa.Column("source_ref", sa.Text()),
        _ts("created_at"),
        sa.CheckConstraint(
            "status IN ('proposed', 'confirmed', 'cancelled')",
            name="ck_calendar_events_status_valid",
        ),
        sa.CheckConstraint(
            "ends_at >= starts_at", name="ck_calendar_events_ends_after_start"
        ),
    )
    op.create_index("ix_calendar_events_owner_id", "calendar_events", ["owner_id"])
    op.create_index(
        "ix_calendar_events_owner_starts", "calendar_events", ["owner_id", "starts_at"]
    )


def downgrade() -> None:
    for table in ("calendar_events", "decisions", "approvals", "messages", "tasks"):
        op.drop_table(table)
