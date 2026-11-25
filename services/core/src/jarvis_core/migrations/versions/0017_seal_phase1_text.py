"""Seal the Phase 1 tables' free text (ADR 0009, found by the schema test).

approvals.target and .summary (who an action goes to and what it says),
decisions.title and .reasoning, and calendar_events.title and .location
hold personal text. Needs the keyrings when there are rows (see 0013).

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from jarvis_core.db import sealed

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS: dict[str, tuple[str, ...]] = {
    "approvals": ("target", "summary"),
    "decisions": ("title", "reasoning"),
    "calendar_events": ("title", "location"),
}
WIDEN = {
    "calendar_events": {"title": 200, "location": 300},
    "decisions": {"title": 200},
}


def _convert(conn: sa.Connection, forward: bool) -> None:
    for table, columns in COLUMNS.items():
        cols = ", ".join(columns)
        rows = conn.execute(sa.text(f"SELECT id, owner_id, {cols} FROM {table}")).all()  # noqa: S608
        for row in rows:
            values: dict[str, str | None] = {}
            for column in columns:
                value = getattr(row, column)
                if value is None:
                    values[column] = None
                    continue
                ctx = {
                    "table": table,
                    "column": column,
                    "owner_id": row.owner_id,
                    "row_id": row.id,
                }
                convert = sealed.seal if forward else sealed.unseal
                values[column] = convert(value, **ctx)
            sets = ", ".join(f"{c} = :{c}" for c in columns)
            conn.execute(
                sa.text(f"UPDATE {table} SET {sets} WHERE id = :id"),  # noqa: S608
                {**values, "id": row.id},
            )


def upgrade() -> None:
    for table, columns in WIDEN.items():
        for column in columns:
            op.alter_column(table, column, type_=sa.Text())
    _convert(op.get_bind(), forward=True)


def downgrade() -> None:
    _convert(op.get_bind(), forward=False)
    for table, columns in WIDEN.items():
        for column, length in columns.items():
            op.alter_column(table, column, type_=sa.String(length))
