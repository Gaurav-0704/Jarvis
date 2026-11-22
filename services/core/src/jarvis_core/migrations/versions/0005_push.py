"""Web Push: encrypted subscriptions per device, approval reminder fields.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-22
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "push_subscriptions",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_push_subscriptions"),
        sa.Column(
            "owner_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                ondelete="CASCADE",
                name="fk_push_subscriptions_owner_id_users",
            ),
            nullable=False,
        ),
        sa.Column(
            "device_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "devices.id",
                ondelete="CASCADE",
                name="fk_push_subscriptions_device_id_devices",
            ),
            nullable=False,
        ),
        sa.Column("endpoint_hash", sa.LargeBinary(), nullable=False),
        sa.Column("data_enc", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint(
            "endpoint_hash", name="uq_push_subscriptions_endpoint_hash"
        ),
    )
    op.create_index(
        "ix_push_subscriptions_owner_id", "push_subscriptions", ["owner_id"]
    )
    op.create_index(
        "ix_push_subscriptions_device_id", "push_subscriptions", ["device_id"]
    )
    op.add_column("approvals", sa.Column("seen_at", sa.DateTime(timezone=True)))
    op.add_column(
        "approvals",
        sa.Column("notified_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "approvals", sa.Column("last_notified_at", sa.DateTime(timezone=True))
    )


def downgrade() -> None:
    for column in ("last_notified_at", "notified_count", "seen_at"):
        op.drop_column("approvals", column)
    op.drop_table("push_subscriptions")
