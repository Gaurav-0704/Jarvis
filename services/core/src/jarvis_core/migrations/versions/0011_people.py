"""People cards and their facts; commitments link to a person (#53).

Existing commitments are linked to a (suggested) person card by name.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _owner(table: str) -> sa.Column[object]:
    return sa.Column(
        "owner_id",
        UUID(as_uuid=True),
        sa.ForeignKey(
            "users.id", ondelete="CASCADE", name=f"fk_{table}_owner_id_users"
        ),
        nullable=False,
    )


def _stamps() -> list[sa.Column[object]]:
    return [
        sa.Column(
            name,
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        )
        for name in ("created_at", "updated_at")
    ]


def upgrade() -> None:
    op.create_table(
        "people",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_people"),
        _owner("people"),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("name_key", sa.String(120), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="suggested"),
        *_stamps(),
        sa.CheckConstraint(
            "status IN ('suggested', 'known')", name="ck_people_status_valid"
        ),
        sa.UniqueConstraint("owner_id", "name_key", name="uq_people_owner_name"),
    )
    op.create_index("ix_people_owner_id", "people", ["owner_id"])
    op.create_table(
        "person_facts",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_person_facts"),
        _owner("person_facts"),
        sa.Column(
            "person_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "people.id",
                ondelete="CASCADE",
                name="fk_person_facts_person_id_people",
            ),
            nullable=False,
        ),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("text", sa.String(300), nullable=False),
        sa.Column("month", sa.Integer()),
        sa.Column("day", sa.Integer()),
        sa.Column("year", sa.Integer()),
        sa.Column("status", sa.String(16), nullable=False, server_default="suggested"),
        sa.Column("source_ref", sa.String(80), nullable=False),
        sa.Column(
            "task_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "tasks.id", ondelete="SET NULL", name="fk_person_facts_task_id_tasks"
            ),
        ),
        sa.Column(
            "possible_duplicate_of",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "person_facts.id",
                ondelete="SET NULL",
                name="fk_person_facts_possible_duplicate_of_person_facts",
            ),
        ),
        *_stamps(),
        sa.CheckConstraint(
            "kind IN ('want', 'date')", name="ck_person_facts_kind_valid"
        ),
        sa.CheckConstraint(
            "status IN ('suggested', 'accepted', 'dismissed')",
            name="ck_person_facts_status_valid",
        ),
        sa.CheckConstraint(
            "(kind = 'date') = (month IS NOT NULL AND day IS NOT NULL)",
            name="ck_person_facts_date_has_day",
        ),
        sa.CheckConstraint(
            "month IS NULL OR month BETWEEN 1 AND 12",
            name="ck_person_facts_month_range",
        ),
        sa.CheckConstraint(
            "day IS NULL OR day BETWEEN 1 AND 31", name="ck_person_facts_day_range"
        ),
    )
    op.create_index("ix_person_facts_owner_id", "person_facts", ["owner_id"])
    op.create_index(
        "ix_person_facts_person_status", "person_facts", ["person_id", "status"]
    )
    op.add_column(
        "commitments",
        sa.Column(
            "person_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "people.id", ondelete="SET NULL", name="fk_commitments_person_id_people"
            ),
        ),
    )
    op.create_index("ix_commitments_person_id", "commitments", ["person_id"])
    # Link existing commitments to a person card by name.
    op.execute(
        r"""
        WITH named AS (
            SELECT owner_id, status, created_at, btrim(who) AS name,
                   lower(regexp_replace(btrim(who), '\s+', ' ', 'g')) AS name_key
            FROM commitments
        )
        INSERT INTO people (id, owner_id, name, name_key, status)
        SELECT DISTINCT ON (owner_id, name_key)
               gen_random_uuid(), owner_id, name, name_key,
               CASE WHEN bool_or(status IN ('open', 'done'))
                         OVER (PARTITION BY owner_id, name_key)
                    THEN 'known' ELSE 'suggested' END
        FROM named
        ORDER BY owner_id, name_key, created_at
        ON CONFLICT DO NOTHING
        """
    )
    op.execute(
        r"""
        UPDATE commitments c SET person_id = p.id
        FROM people p
        WHERE p.owner_id = c.owner_id
          AND p.name_key = lower(regexp_replace(btrim(c.who), '\s+', ' ', 'g'))
        """
    )


def downgrade() -> None:
    op.drop_index("ix_commitments_person_id", table_name="commitments")
    op.drop_column("commitments", "person_id")
    op.drop_table("person_facts")
    op.drop_table("people")
