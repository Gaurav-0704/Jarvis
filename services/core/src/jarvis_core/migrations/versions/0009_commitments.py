"""Commitments: promises by and to the owner, suggested until accepted (#52).

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "commitments",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_commitments"),
        sa.Column(
            "owner_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id", ondelete="CASCADE", name="fk_commitments_owner_id_users"
            ),
            nullable=False,
        ),
        sa.Column("who", sa.String(120), nullable=False),
        sa.Column("what", sa.String(300), nullable=False),
        sa.Column("due", sa.Date()),
        sa.Column("direction", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="suggested"),
        sa.Column("source_ref", sa.String(80), nullable=False),
        sa.Column(
            "task_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "tasks.id", ondelete="SET NULL", name="fk_commitments_task_id_tasks"
            ),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('suggested', 'open', 'done', 'dismissed')",
            name="ck_commitments_status_valid",
        ),
        sa.CheckConstraint(
            "direction IN ('by_me', 'to_me')", name="ck_commitments_direction_valid"
        ),
    )
    op.create_index("ix_commitments_owner_id", "commitments", ["owner_id"])
    op.create_index(
        "ix_commitments_owner_status_due",
        "commitments",
        ["owner_id", "status", "due"],
    )


def downgrade() -> None:
    op.drop_table("commitments")
