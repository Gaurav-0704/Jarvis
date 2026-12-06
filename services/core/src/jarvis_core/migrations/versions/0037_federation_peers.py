"""Federation peers and received peer messages (Phase 10 slice 2, ADR 0034).

A peer's origin and name are sealed, as is every message body (rule 7: the
text is untrusted and stays sealed at rest). Unpairing deletes a peer and,
by cascade, its messages (D10).

Revision ID: 0037
Revises: 0035 (re-parented on 0036 when Track A's native handoffs land)
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0037"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "federation_peers",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("my_handle", sa.String(26), nullable=False),
        sa.Column("their_handle", sa.String(26), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("signing_public", sa.LargeBinary(), nullable=False),
        sa.Column("encryption_public", sa.LargeBinary(), nullable=False),
        sa.Column("fingerprint", sa.String(48), nullable=False),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "level IN ('friend', 'partner')", name="ck_federation_peers_level_valid"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'active')", name="ck_federation_peers_status_valid"
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_federation_peers_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_federation_peers"),
        sa.UniqueConstraint("my_handle", name="uq_federation_peers_my_handle"),
        sa.UniqueConstraint(
            "owner_id", "their_handle", name="uq_federation_peer_theirs"
        ),
    )
    op.create_index("ix_federation_peers_owner_id", "federation_peers", ["owner_id"])
    op.create_table(
        "peer_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("peer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("msg_id", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("word_count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_peer_messages_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["peer_id"],
            ["federation_peers.id"],
            name="fk_peer_messages_peer_id_federation_peers",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_peer_messages"),
        sa.UniqueConstraint("owner_id", "peer_id", "msg_id", name="uq_peer_message"),
    )
    op.create_index("ix_peer_messages_owner_id", "peer_messages", ["owner_id"])
    op.create_index("ix_peer_messages_peer_id", "peer_messages", ["peer_id"])
    op.create_index(
        "ix_peer_messages_owner_received", "peer_messages", ["owner_id", "received_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_peer_messages_owner_received", "peer_messages")
    op.drop_index("ix_peer_messages_peer_id", "peer_messages")
    op.drop_index("ix_peer_messages_owner_id", "peer_messages")
    op.drop_table("peer_messages")
    op.drop_index("ix_federation_peers_owner_id", "federation_peers")
    op.drop_table("federation_peers")
