"""Held-back scope items the owner can review (#58 follow-up).

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "held_items",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_held_items"),
        sa.Column(
            "owner_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id", ondelete="CASCADE", name="fk_held_items_owner_id_users"
            ),
            nullable=False,
        ),
        sa.Column(
            "task_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "tasks.id", ondelete="CASCADE", name="fk_held_items_task_id_tasks"
            ),
            nullable=False,
        ),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("item", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="held"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('held', 'released', 'dismissed')",
            name="ck_held_items_status_valid",
        ),
        sa.CheckConstraint(
            "reason IN ('kind_not_in_scope', 'person_not_in_scope')",
            name="ck_held_items_reason_valid",
        ),
    )
    op.create_index("ix_held_items_owner_id", "held_items", ["owner_id"])
    op.create_index("ix_held_items_owner_task", "held_items", ["owner_id", "task_id"])


def downgrade() -> None:
    op.drop_table("held_items")
