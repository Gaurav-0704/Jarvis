"""Structured task scope (#58); seal task titles and scopes (ADR 0009).

Task titles and scopes hold what the owner asked for ("Remind me to buy
Maya's gift..."), so they are sealed like messages. Needs the keyrings
when there are rows (see 0013).

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from jarvis_core.db import sealed

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEALED = ("title", "scope")


def _convert(conn: sa.Connection, forward: bool) -> None:
    rows = conn.execute(sa.text("SELECT id, owner_id, title, scope FROM tasks")).all()
    for row in rows:
        values: dict[str, str | None] = {}
        for column in SEALED:
            value = getattr(row, column)
            if value is None:
                values[column] = None
                continue
            ctx = {
                "table": "tasks",
                "column": column,
                "owner_id": row.owner_id,
                "row_id": row.id,
            }
            convert = sealed.seal if forward else sealed.unseal
            values[column] = convert(value, **ctx)
        conn.execute(
            sa.text("UPDATE tasks SET title = :title, scope = :scope WHERE id = :id"),
            {**values, "id": row.id},
        )


def upgrade() -> None:
    op.alter_column("tasks", "title", type_=sa.Text())
    op.add_column(
        "tasks",
        sa.Column("scope_kinds", JSONB(), nullable=False, server_default="[]"),
    )
    op.add_column("tasks", sa.Column("scope_people", sa.Text()))
    _convert(op.get_bind(), forward=True)


def downgrade() -> None:
    op.execute("UPDATE tasks SET scope_people = NULL")
    _convert(op.get_bind(), forward=False)
    op.drop_column("tasks", "scope_people")
    op.drop_column("tasks", "scope_kinds")
    op.alter_column("tasks", "title", type_=sa.String(200))
