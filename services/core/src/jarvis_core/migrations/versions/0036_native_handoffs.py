"""Native passkey hand-offs (Phase 9 slice 2a, #263, ADR 0023).

``native_handoffs``: one row per passkey ceremony run for a native app in
the system browser sheet (link, step-up, approve). Only SHA-256 hashes of
the ceremony token, the result code and the app's verifier are stored.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _uuid(name: str, *, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(name, postgresql.UUID(as_uuid=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "native_handoffs",
        _uuid("id"),
        _uuid("owner_id"),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("jkt", sa.String(64), nullable=False),
        _uuid("session_id", nullable=True),
        _uuid("approval_id", nullable=True),
        _uuid("link_id", nullable=True),
        sa.Column("token_hash", sa.LargeBinary(), nullable=True),
        sa.Column("verifier_hash", sa.String(64), nullable=False),
        sa.Column("result_hash", sa.LargeBinary(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('link', 'step_up', 'approve')",
            name="ck_native_handoffs_kind_valid",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'done', 'claimed', 'failed')",
            name="ck_native_handoffs_status_valid",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_native_handoffs_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["sessions.id"],
            name="fk_native_handoffs_session_id_sessions",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["approval_id"],
            ["approvals.id"],
            name="fk_native_handoffs_approval_id_approvals",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["link_id"],
            ["device_links.id"],
            name="fk_native_handoffs_link_id_device_links",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_native_handoffs"),
    )
    op.create_index("ix_native_handoffs_owner_id", "native_handoffs", ["owner_id"])
    op.create_index(
        "ix_native_handoffs_token_hash", "native_handoffs", ["token_hash"], unique=True
    )
    op.create_index(
        "ix_native_handoffs_result_hash",
        "native_handoffs",
        ["result_hash"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_table("native_handoffs")
