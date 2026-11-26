"""Reminders are stored as suggestions (#74): commitment direction ``self``.

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "direction IN ('by_me', 'to_me')"
NEW = "direction IN ('by_me', 'to_me', 'self')"
NAME = "ck_commitments_direction_valid"


def upgrade() -> None:
    op.drop_constraint(NAME, "commitments", type_="check")
    op.create_check_constraint(NAME, "commitments", NEW)


def downgrade() -> None:
    # Reminders have no place in the old schema; downgrades are refused in
    # staging and production (jarvis_core.migrate).
    op.execute("DELETE FROM commitments WHERE direction = 'self'")
    op.drop_constraint(NAME, "commitments", type_="check")
    op.create_check_constraint(NAME, "commitments", OLD)
