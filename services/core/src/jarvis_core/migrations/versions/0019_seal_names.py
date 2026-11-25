"""Seal the owner's display name, device names and passkey ceremony state.

users.display_name and devices.name are personal; auth_challenges.data
holds both names during a registration (the column is renamed payload).
Challenges are single-use and expire within minutes, so pending ones are
deleted rather than converted (an owner mid-registration starts again).
Needs the keyrings when
there are user or device rows (see 0013).

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from jarvis_core.db import sealed

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = {"users": "display_name", "devices": "name"}


def _convert(conn: sa.Connection, forward: bool) -> None:
    for table, column in COLUMNS.items():
        rows = conn.execute(
            sa.text(f"SELECT id, owner_id, {column} AS v FROM {table}")  # noqa: S608
        ).all()
        for row in rows:
            ctx = {
                "table": table,
                "column": column,
                "owner_id": row.owner_id,
                "row_id": row.id,
            }
            value = (
                sealed.seal(row.v, **ctx) if forward else sealed.unseal(row.v, **ctx)
            )
            conn.execute(
                sa.text(f"UPDATE {table} SET {column} = :v WHERE id = :id"),  # noqa: S608
                {"v": value, "id": row.id},
            )


def upgrade() -> None:
    op.execute("DELETE FROM auth_challenges")
    op.alter_column(
        "auth_challenges",
        "data",
        new_column_name="payload",
        type_=sa.Text(),
        postgresql_using="data::text",
    )
    for table, column in COLUMNS.items():
        op.alter_column(table, column, type_=sa.Text())
    _convert(op.get_bind(), forward=True)


def downgrade() -> None:
    _convert(op.get_bind(), forward=False)
    for table, column in COLUMNS.items():
        op.alter_column(table, column, type_=sa.String(200))
    op.execute("DELETE FROM auth_challenges")
    op.alter_column(
        "auth_challenges",
        "payload",
        new_column_name="data",
        type_=JSONB(),
        postgresql_using="payload::jsonb",
    )
