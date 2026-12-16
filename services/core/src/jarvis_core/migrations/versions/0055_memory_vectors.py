"""Sealed memory vectors and the per-owner memory generation (Phase 13
slice 13.1b, ADR 0046, D2 option (a)).

``memory_vectors``: one sealed float32 vector per memory and embedding
model, keyed to the memory by ``(owner_id, item_id)`` so it can only point
at the same owner's memory, and deleted with it.
``memory_settings.generation`` and ``vector_token``: bumped (the token made
random) by every memory or vector write; a vector cache whose pair differs
reloads before it answers. The token stops a rolled-back change and a later
one from looking the same.

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "memory_vectors",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("model", sa.String(length=96), nullable=False),
        sa.Column("dims", sa.Integer(), nullable=False),
        sa.Column("vector", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "dims BETWEEN 8 AND 4096", name=op.f("ck_memory_vectors_dims_valid")
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "item_id"],
            ["memory_items.owner_id", "memory_items.id"],
            name="fk_memory_vectors_item_id_same_owner",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_memory_vectors_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_vectors")),
        sa.UniqueConstraint("item_id", "model", name="uq_memory_vectors_item_model"),
    )
    op.create_index(
        op.f("ix_memory_vectors_owner_id"), "memory_vectors", ["owner_id"], unique=False
    )
    op.create_index(
        "ix_memory_vectors_owner_model",
        "memory_vectors",
        ["owner_id", "model"],
        unique=False,
    )
    op.add_column(
        "memory_settings",
        sa.Column("generation", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.add_column(
        "memory_settings", sa.Column("vector_token", sa.UUID(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("memory_settings", "vector_token")
    op.drop_column("memory_settings", "generation")
    op.drop_index("ix_memory_vectors_owner_model", table_name="memory_vectors")
    op.drop_index(op.f("ix_memory_vectors_owner_id"), table_name="memory_vectors")
    op.drop_table("memory_vectors")
