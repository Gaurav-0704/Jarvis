"""Federation identities and seen message ids (Phase 10 slice 1, ADR 0034).

Private keys are sealed (ADR 0009); public keys and fingerprints are not
secret. Seen ids are random and expire 12 minutes after a message was sent.

Revision ID: 0035
Revises: 0033 (re-parented on 0034 when Track B's web reader migration lands)
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0035"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "federation_identities",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("signing_private", sa.Text(), nullable=False),
        sa.Column("encryption_private", sa.Text(), nullable=False),
        sa.Column("signing_public", sa.LargeBinary(), nullable=False),
        sa.Column("encryption_public", sa.LargeBinary(), nullable=False),
        sa.Column("fingerprint", sa.String(48), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_federation_identities_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_federation_identities"),
        sa.UniqueConstraint("owner_id", name="uq_federation_identities_owner_id"),
    )
    op.create_table(
        "federation_seen_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sender", sa.String(32), nullable=False),
        sa.Column("msg_id", sa.String(32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_federation_seen_messages_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_federation_seen_messages"),
        sa.UniqueConstraint("owner_id", "sender", "msg_id", name="uq_federation_seen"),
    )
    op.create_index(
        "ix_federation_seen_messages_owner_id",
        "federation_seen_messages",
        ["owner_id"],
    )
    op.create_index(
        "ix_federation_seen_expires_at", "federation_seen_messages", ["expires_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_federation_seen_expires_at", "federation_seen_messages")
    op.drop_index("ix_federation_seen_messages_owner_id", "federation_seen_messages")
    op.drop_table("federation_seen_messages")
    op.drop_table("federation_identities")
