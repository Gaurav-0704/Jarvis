"""Tasks record the owner's request: scope text and origin message (#50, #58).

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("scope", sa.Text()))
    op.add_column(
        "tasks",
        sa.Column(
            "origin_message_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "messages.id",
                ondelete="SET NULL",
                name="fk_tasks_origin_message_id_messages",
            ),
        ),
    )


def downgrade() -> None:
    op.drop_column("tasks", "origin_message_id")
    op.drop_column("tasks", "scope")
