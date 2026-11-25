"""Quick captures: source records that open a task (#54).

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "captures",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_captures"),
        sa.Column(
            "owner_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id", ondelete="CASCADE", name="fk_captures_owner_id_users"
            ),
            nullable=False,
        ),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "task_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "tasks.id", ondelete="SET NULL", name="fk_captures_task_id_tasks"
            ),
        ),
        sa.Column(
            "message_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "messages.id",
                ondelete="SET NULL",
                name="fk_captures_message_id_messages",
            ),
        ),
        sa.UniqueConstraint("message_id", name="uq_captures_message_id"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_captures_owner_id", "captures", ["owner_id"])
    op.create_index("ix_captures_owner_created", "captures", ["owner_id", "created_at"])


def downgrade() -> None:
    op.drop_table("captures")
