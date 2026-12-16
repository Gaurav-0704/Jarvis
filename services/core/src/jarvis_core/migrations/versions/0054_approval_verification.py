"""Approvals name the verification of the proposal that created them (Phase 12 D4).

``approvals.verification_id``: set when a verified run proposes the action
(the Business department's research pages), so the approval card shows the
verifier result for that proposal, never another run's. The key is
``(owner_id, verification_id)`` → ``verifications(owner_id, id)``, so the
verification is always the same owner's. Existing approvals stay without
one: the card says "Not verified".

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_verifications_owner_id_id", "verifications", ["owner_id", "id"]
    )
    op.add_column("approvals", sa.Column("verification_id", UUID(as_uuid=True)))
    op.create_foreign_key(
        "fk_approvals_verification_same_owner",
        "approvals",
        "verifications",
        ["owner_id", "verification_id"],
        ["owner_id", "id"],
        # If the run is ever deleted, only the link is cleared and the card
        # says "Not verified" (PostgreSQL 15+: a column list).
        ondelete="SET NULL (verification_id)",
    )


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.drop_constraint(
        "fk_approvals_verification_same_owner", "approvals", type_="foreignkey"
    )
    op.drop_column("approvals", "verification_id")
    op.drop_constraint("uq_verifications_owner_id_id", "verifications", type_="unique")
