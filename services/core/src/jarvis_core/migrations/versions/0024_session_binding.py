"""Sessions bound to a client key, idle timeout, used proof ids (#17, ADR 0016).

Existing sessions get no key (``jkt`` null) and are refused from now on, so
everyone signs in again once after this deploy.

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("jkt", sa.String(64), nullable=True))
    op.add_column(
        "sessions",
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_table(
        "dpop_proofs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("jkt", sa.String(64), nullable=False),
        sa.Column("jti_hash", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_dpop_proofs_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_dpop_proofs"),
        sa.UniqueConstraint("jkt", "jti_hash", name="uq_dpop_proofs_jti"),
    )
    op.create_index("ix_dpop_proofs_owner_id", "dpop_proofs", ["owner_id"])
    op.create_index("ix_dpop_proofs_expires_at", "dpop_proofs", ["expires_at"])


def downgrade() -> None:
    op.drop_table("dpop_proofs")
    op.drop_column("sessions", "last_seen_at")
    op.drop_column("sessions", "jkt")
