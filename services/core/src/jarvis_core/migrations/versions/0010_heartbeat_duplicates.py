"""Task run heartbeats; possible duplicate links on commitments.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("task_runs", sa.Column("heartbeat_at", sa.DateTime(timezone=True)))
    op.add_column(
        "commitments",
        sa.Column(
            "possible_duplicate_of",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "commitments.id",
                ondelete="SET NULL",
                name="fk_commitments_possible_duplicate_of_commitments",
            ),
        ),
    )


def downgrade() -> None:
    op.drop_column("commitments", "possible_duplicate_of")
    op.drop_column("task_runs", "heartbeat_at")
