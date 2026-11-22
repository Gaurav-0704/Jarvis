"""Sessions record when they last proved a passkey (for step-up checks).

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "sessions",
        sa.Column(
            "authenticated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    # Existing sessions last proved a passkey when they were created, not at
    # migration time; otherwise every pre-existing session would pass step-up
    # for the first few minutes after deploy.
    op.execute("UPDATE sessions SET authenticated_at = created_at")


def downgrade() -> None:
    op.drop_column("sessions", "authenticated_at")
