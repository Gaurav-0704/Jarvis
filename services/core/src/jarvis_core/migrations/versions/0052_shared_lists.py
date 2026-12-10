"""Shared lists with a Partner peer (Phase 10 slice 4e, D5).

``shared_lists`` and ``shared_list_items``: each owner's own copy of a list
shared with one peer (name and lines sealed). ``shared_list_changes``: a
change the peer sent, applied only by the owner's signed approval.

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0052"
down_revision: str | None = "0051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _id() -> sa.Column[object]:
    return sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False)


def _owner() -> sa.Column[object]:
    return sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False)


def _created() -> sa.Column[object]:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.func.now(),
        nullable=False,
    )


def _owner_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["owner_id"],
        ["users.id"],
        name=f"fk_{table}_owner_id_users",
        ondelete="CASCADE",
    )


def _peer_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["peer_id"],
        ["federation_peers.id"],
        name=f"fk_{table}_peer_id_federation_peers",
        ondelete="CASCADE",
    )


def upgrade() -> None:
    op.create_table(
        "shared_lists",
        _id(),
        _owner(),
        sa.Column("peer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("list_id", sa.String(32), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("origin", sa.String(8), nullable=False),
        _created(),
        sa.CheckConstraint(
            "origin IN ('mine', 'theirs')",
            name=op.f("ck_shared_lists_origin_valid"),
        ),
        _owner_fk("shared_lists"),
        _peer_fk("shared_lists"),
        sa.PrimaryKeyConstraint("id", name="pk_shared_lists"),
        sa.UniqueConstraint("owner_id", "peer_id", "list_id", name="uq_shared_list"),
    )
    op.create_index("ix_shared_lists_owner_id", "shared_lists", ["owner_id"])
    op.create_index("ix_shared_lists_peer_id", "shared_lists", ["peer_id"])
    op.create_table(
        "shared_list_items",
        _id(),
        _owner(),
        sa.Column("list_row_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("item_id", sa.String(32), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("done", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("source_ref", sa.String(80), nullable=False),
        _created(),
        _owner_fk("shared_list_items"),
        sa.ForeignKeyConstraint(
            ["list_row_id"],
            ["shared_lists.id"],
            name="fk_shared_list_items_list_row_id_shared_lists",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_shared_list_items"),
        sa.UniqueConstraint("list_row_id", "item_id", name="uq_shared_list_item"),
    )
    op.create_index("ix_shared_list_items_owner_id", "shared_list_items", ["owner_id"])
    op.create_index(
        "ix_shared_list_items_list_row_id", "shared_list_items", ["list_row_id"]
    )
    op.create_table(
        "shared_list_changes",
        _id(),
        _owner(),
        sa.Column("peer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("list_id", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), server_default="open", nullable=False),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column("apply_approval_id", postgresql.UUID(as_uuid=True), nullable=True),
        _created(),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("skipped", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "status IN ('open', 'applying', 'applied', 'declined', 'failed')",
            name=op.f("ck_shared_list_changes_status_valid"),
        ),
        _owner_fk("shared_list_changes"),
        _peer_fk("shared_list_changes"),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["peer_messages.id"],
            name="fk_shared_list_changes_message_id_peer_messages",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["apply_approval_id"],
            ["approvals.id"],
            name="fk_shared_list_changes_apply_approval_id_approvals",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_shared_list_changes"),
        sa.UniqueConstraint("message_id", name="uq_shared_list_changes_message_id"),
    )
    op.create_index(
        "ix_shared_list_changes_owner_id", "shared_list_changes", ["owner_id"]
    )
    op.create_index(
        "ix_shared_list_changes_owner_peer_created",
        "shared_list_changes",
        ["owner_id", "peer_id", "created_at"],
    )
    op.create_index(
        "ix_shared_list_changes_peer_id", "shared_list_changes", ["peer_id"]
    )
    op.create_index(
        "ix_shared_list_changes_apply_approval_id",
        "shared_list_changes",
        ["apply_approval_id"],
    )


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.drop_table("shared_list_changes")
    op.drop_table("shared_list_items")
    op.drop_table("shared_lists")
