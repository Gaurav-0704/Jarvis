"""Ask before a costly turn (ADR 0043 D4, #419).

* ``settings.confirm_above_usd``: the owner's ask-first amount in USD. NULL
  means the default (``plan_cost.DEFAULT_CONFIRM_ABOVE_USD``).
* ``plan_confirmations``: one row per paused turn. The id is the single-use
  "Go ahead" the app sends, bound to its owner, task and turn. ``plan`` is
  sealed (it holds the CEO's brief). At most one pending or confirmed row
  per task. ``board_usd`` is the Board's share of the estimate;
  ``seen_message_id`` the newest owner message the plan saw.

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAX_CONFIRM_ABOVE_USD = 100  # models.MAX_CONFIRM_ABOVE_USD at this revision


def upgrade() -> None:
    op.add_column("settings", sa.Column("confirm_above_usd", sa.Numeric(10, 4)))
    op.create_check_constraint(
        "ck_settings_confirm_above_usd_valid",
        "settings",
        "confirm_above_usd IS NULL OR confirm_above_usd BETWEEN 0 AND "
        f"{MAX_CONFIRM_ABOVE_USD}",
    )
    op.create_table(
        "plan_confirmations",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", UUID(as_uuid=True), nullable=False),
        sa.Column("task_id", UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("plan", sa.Text(), nullable=False),
        sa.Column("estimate_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("board_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
        sa.Column("seen_message_id", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('pending', 'confirmed', 'consumed', 'superseded')",
            name="ck_plan_confirmations_status_valid",
        ),
        sa.CheckConstraint(
            "estimate_usd >= 0", name="ck_plan_confirmations_estimate_valid"
        ),
        sa.CheckConstraint(
            "board_usd >= 0 AND board_usd <= estimate_usd",
            name="ck_plan_confirmations_board_valid",
        ),
        sa.ForeignKeyConstraint(
            ["seen_message_id"],
            ["messages.id"],
            name="fk_plan_confirmations_seen_message_id_messages",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_plan_confirmations_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_plan_confirmations_task_id_tasks",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["task_runs.id"],
            name="fk_plan_confirmations_run_id_task_runs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_plan_confirmations"),
    )
    op.create_index(
        "ix_plan_confirmations_owner_id", "plan_confirmations", ["owner_id"]
    )
    op.create_index(
        "ix_plan_confirmations_task_created",
        "plan_confirmations",
        ["task_id", "created_at"],
    )
    op.create_index(
        "uq_plan_confirmations_one_open",
        "plan_confirmations",
        ["task_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'confirmed')"),
    )


def downgrade() -> None:
    op.drop_table("plan_confirmations")
    op.drop_constraint("ck_settings_confirm_above_usd_valid", "settings", type_="check")
    op.drop_column("settings", "confirm_above_usd")
