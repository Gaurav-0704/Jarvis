"""Approvals name the refused approval they were proposed again from (#401).

``approvals.proposed_from``: set by "Propose again" (#370). It replaces the
scan of audit details (``approval.proposed_again``, ``details.from``) that had
no index. The key is ``(owner_id, proposed_from)`` → ``approvals(owner_id,
id)``, so a parent is always the same owner's. Existing children are filled
in from the audit log; the audit entries stay as they are (written by code,
append-only).

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Children proposed before this revision: the audit entry names both. Only
# pairs of the same owner, and only ids that exist, are copied.
BACKFILL = """
        UPDATE approvals AS child
        SET proposed_from = parent.id
        FROM audit_log AS a
        JOIN approvals AS parent
          ON parent.owner_id = a.owner_id
         AND 'approval:' || parent.id::text = a.details->>'from'
        WHERE a.action = 'approval.proposed_again'
          AND a.owner_id = child.owner_id
          AND a.target = 'approval:' || child.id::text
          AND child.proposed_from IS NULL
"""


def upgrade() -> None:
    op.add_column("approvals", sa.Column("proposed_from", UUID(as_uuid=True)))
    op.create_unique_constraint(
        "uq_approvals_owner_id_id", "approvals", ["owner_id", "id"]
    )
    op.create_foreign_key(
        "fk_approvals_proposed_from_same_owner",
        "approvals",
        "approvals",
        ["owner_id", "proposed_from"],
        ["owner_id", "id"],
    )
    op.create_index(
        "ix_approvals_owner_id_proposed_from",
        "approvals",
        ["owner_id", "proposed_from"],
    )
    op.execute(BACKFILL)


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.drop_index("ix_approvals_owner_id_proposed_from", table_name="approvals")
    op.drop_constraint(
        "fk_approvals_proposed_from_same_owner", "approvals", type_="foreignkey"
    )
    op.drop_constraint("uq_approvals_owner_id_id", "approvals", type_="unique")
    op.drop_column("approvals", "proposed_from")
