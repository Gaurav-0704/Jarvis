"""Verification desk records (#56): one row per desk run, with L1 reasons
for reject-rate counting.

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "verifications",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_verifications"),
        sa.Column(
            "owner_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id", ondelete="CASCADE", name="fk_verifications_owner_id_users"
            ),
            nullable=False,
        ),
        sa.Column(
            "message_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "messages.id",
                ondelete="CASCADE",
                name="fk_verifications_message_id_messages",
            ),
        ),
        sa.UniqueConstraint("message_id", name="uq_verifications_message_id"),
        sa.Column(
            "task_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "tasks.id", ondelete="SET NULL", name="fk_verifications_task_id_tasks"
            ),
        ),
        sa.Column("stakes", sa.String(16), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("confidence", sa.String(8), nullable=False),
        sa.Column("levels", JSONB(), nullable=False),
        sa.Column("subject", sa.String(32), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("l1_ran", sa.Boolean(), nullable=False),
        sa.Column("l1_reasons", JSONB(), nullable=False),
        sa.Column("l1_flags", JSONB(), nullable=False),
        sa.Column("claims", JSONB(), nullable=False, server_default="[]"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "stakes IN ('low', 'routine', 'high')",
            name="ck_verifications_stakes_valid",
        ),
        sa.CheckConstraint(
            "confidence IN ('low', 'medium', 'high')",
            name="ck_verifications_confidence_valid",
        ),
    )
    op.create_index("ix_verifications_owner_id", "verifications", ["owner_id"])
    op.create_index(
        "ix_verifications_owner_subject",
        "verifications",
        ["owner_id", "subject", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("verifications")
