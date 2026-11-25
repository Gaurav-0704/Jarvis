"""Field-level encryption of personal text; keyed name hashes (ADR 0009).

Seals existing values in messages.body, captures.body, commitments.who and
.what, people.name and person_facts.text, and replaces people.name_key
(a lowercased name) with name_hash (HMAC over owner id + name).

Needs the keyrings configured in this process (``jarvis_core.migrate``
does it from JARVIS_ENCRYPTION_KEYS and JARVIS_NAME_HASH_KEYS). With rows
to seal and no keys it fails, and nothing changes (one transaction).

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from jarvis_core.db import sealed

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS: dict[str, tuple[str, ...]] = {
    "messages": ("body",),
    "captures": ("body",),
    "commitments": ("who", "what"),
    "people": ("name",),
    "person_facts": ("text",),
}
WIDEN = {
    "commitments": {"who": 120, "what": 300},
    "people": {"name": 120},
    "person_facts": {"text": 300},
}


def _convert(conn: sa.Connection, forward: bool) -> None:
    for table, columns in COLUMNS.items():
        cols = ", ".join(columns)
        rows = conn.execute(sa.text(f"SELECT id, owner_id, {cols} FROM {table}")).all()  # noqa: S608
        for row in rows:
            values = {}
            for column in columns:
                ctx = {
                    "table": table,
                    "column": column,
                    "owner_id": row.owner_id,
                    "row_id": row.id,
                }
                value = getattr(row, column)
                values[column] = (
                    sealed.seal(value, **ctx)
                    if forward
                    else sealed.unseal(value, **ctx)
                )
            sets = ", ".join(f"{c} = :{c}" for c in columns)
            conn.execute(
                sa.text(f"UPDATE {table} SET {sets} WHERE id = :id"),  # noqa: S608
                {**values, "id": row.id},
            )


def upgrade() -> None:
    conn = op.get_bind()
    for table, columns in WIDEN.items():
        for column in columns:
            op.alter_column(table, column, type_=sa.Text())
    op.add_column("people", sa.Column("name_hash", sa.String(100)))
    for row in conn.execute(sa.text("SELECT id, owner_id, name FROM people")).all():
        conn.execute(
            sa.text("UPDATE people SET name_hash = :h WHERE id = :id"),
            {"h": sealed.name_hash(row.owner_id, row.name), "id": row.id},
        )
    _convert(conn, forward=True)
    op.alter_column("people", "name_hash", nullable=False)
    op.drop_constraint("uq_people_owner_name", "people", type_="unique")
    op.drop_column("people", "name_key")
    op.create_unique_constraint(
        "uq_people_owner_name", "people", ["owner_id", "name_hash"]
    )


def downgrade() -> None:
    conn = op.get_bind()
    _convert(conn, forward=False)
    op.add_column("people", sa.Column("name_key", sa.String(120)))
    conn.execute(
        sa.text(
            r"UPDATE people SET name_key ="
            r" lower(regexp_replace(btrim(name), '\s+', ' ', 'g'))"
        )
    )
    op.alter_column("people", "name_key", nullable=False)
    op.drop_constraint("uq_people_owner_name", "people", type_="unique")
    op.drop_column("people", "name_hash")
    op.create_unique_constraint(
        "uq_people_owner_name", "people", ["owner_id", "name_key"]
    )
    for table, columns in WIDEN.items():
        for column, length in columns.items():
            op.alter_column(table, column, type_=sa.String(length))
