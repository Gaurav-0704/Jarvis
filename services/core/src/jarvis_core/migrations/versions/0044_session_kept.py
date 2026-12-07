"""Kept sessions: "Keep me signed in on this device" (#397, ADR 0041).

``sessions.kept``: the owner chose to keep this device signed in. A kept
session's idle limit is ``JARVIS_SESSION_KEPT_IDLE_HOURS`` (default the
whole 7 days); its expiry stays absolute. Existing sessions are not kept.

The revision number is provisional until the coordinator assigns it.

Revision ID: 0044
Revises: 0042
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0044"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "sessions",
        sa.Column("kept", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.drop_column("sessions", "kept")
