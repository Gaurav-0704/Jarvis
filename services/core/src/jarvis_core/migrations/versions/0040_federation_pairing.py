"""Federation pairing and key rotation (Phase 10 slice 3, ADR 0034, #302).

Invites (lookup hashed, key sealed), the pairing state on a pending peer,
the last accepted hand-over time, and the keys a peer rotated away from.

Revision ID: 0040
Revises: 0037
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0040"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "federation_invites",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("lookup_hash", sa.LargeBinary(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('open', 'used', 'ended')",
            name="ck_federation_invites_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_federation_invites_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_federation_invites"),
        sa.UniqueConstraint("lookup_hash", name="uq_federation_invites_lookup_hash"),
    )
    op.create_index(
        "ix_federation_invites_owner_id", "federation_invites", ["owner_id"]
    )
    op.add_column(
        "federation_peers",
        sa.Column("invite_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_federation_peers_invite_id_federation_invites",
        "federation_peers",
        "federation_invites",
        ["invite_id"],
        ["id"],
        ondelete="SET NULL",
    )
    for name in ("n_a", "b_commit", "n_b"):
        op.add_column("federation_peers", sa.Column(name, sa.LargeBinary()))
    op.add_column("federation_peers", sa.Column("verification_number", sa.String(6)))
    op.add_column(
        "federation_peers",
        sa.Column("number_attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "federation_peers", sa.Column("expires_at", sa.DateTime(timezone=True))
    )
    op.add_column(
        "federation_peers", sa.Column("handover_at", sa.DateTime(timezone=True))
    )
    op.create_table(
        "federation_revoked_keys",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("peer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("signing_public", sa.LargeBinary(), nullable=False),
        sa.Column("encryption_public", sa.LargeBinary(), nullable=False),
        sa.Column(
            "revoked_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_federation_revoked_keys_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["peer_id"],
            ["federation_peers.id"],
            name="fk_federation_revoked_keys_peer_id_federation_peers",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_federation_revoked_keys"),
    )
    op.create_index(
        "ix_federation_revoked_keys_owner_id", "federation_revoked_keys", ["owner_id"]
    )
    op.create_index(
        "ix_federation_revoked_keys_peer_id", "federation_revoked_keys", ["peer_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_federation_revoked_keys_peer_id", "federation_revoked_keys")
    op.drop_index("ix_federation_revoked_keys_owner_id", "federation_revoked_keys")
    op.drop_table("federation_revoked_keys")
    for name in (
        "handover_at",
        "expires_at",
        "number_attempts",
        "verification_number",
        "n_b",
        "b_commit",
        "n_a",
    ):
        op.drop_column("federation_peers", name)
    op.drop_constraint(
        "fk_federation_peers_invite_id_federation_invites",
        "federation_peers",
        type_="foreignkey",
    )
    op.drop_column("federation_peers", "invite_id")
    op.drop_index("ix_federation_invites_owner_id", "federation_invites")
    op.drop_table("federation_invites")
