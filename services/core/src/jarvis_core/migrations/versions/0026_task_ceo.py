"""Which CEO owns a task (#132): ``tasks.ceo``, ``personal`` or ``business``.

Every existing task was worked by the Personal CEO, so the column is added
with that default and stays not null.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tasks",
        sa.Column("ceo", sa.String(16), nullable=False, server_default="personal"),
    )
    op.create_check_constraint(
        "ck_tasks_ceo_valid", "tasks", "ceo IN ('personal', 'business')"
    )


def downgrade() -> None:
    # Business tasks have no place in the old schema; downgrades are refused
    # in staging and production (jarvis_core.migrate).
    op.drop_constraint("ck_tasks_ceo_valid", "tasks", type_="check")
    op.drop_column("tasks", "ceo")
