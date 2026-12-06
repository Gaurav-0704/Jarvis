"""Web pages: retention, owner delete, and the reader sweep's index (#269,
#299).

* ``status`` and ``read_status`` gain ``purged``: the page's text and reading
  were dropped (after the retention period, or by the owner). The row stays
  as the record (sealed URL, status, size, flags).
* Partial indexes for the scheduler's passes: unread fetched pages (the
  reader sweep) and fetched pages by date (the retention purge).

Revision ID: 0039
Revises: 0035
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _checks(statuses: str, read_statuses: str) -> None:
    op.drop_constraint("ck_web_pages_status_valid", "web_pages", type_="check")
    op.create_check_constraint(
        "ck_web_pages_status_valid", "web_pages", f"status IN {statuses}"
    )
    op.drop_constraint("ck_web_pages_read_status_valid", "web_pages", type_="check")
    op.create_check_constraint(
        "ck_web_pages_read_status_valid", "web_pages", f"read_status IN {read_statuses}"
    )


def upgrade() -> None:
    _checks(
        "('fetched', 'failed', 'purged')",
        "('pending', 'read', 'refused', 'skipped', 'failed', 'purged')",
    )
    op.create_index(
        "ix_web_pages_unread",
        "web_pages",
        ["approval_id"],
        postgresql_where=sa.text("status = 'fetched' AND read_status = 'pending'"),
    )
    op.create_index(
        "ix_web_pages_fetched_at",
        "web_pages",
        ["fetched_at"],
        postgresql_where=sa.text("status = 'fetched'"),
    )


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.drop_index("ix_web_pages_fetched_at", table_name="web_pages")
    op.drop_index("ix_web_pages_unread", table_name="web_pages")
    op.execute("DELETE FROM web_pages WHERE status = 'purged'")
    _checks(
        "('fetched', 'failed')",
        "('pending', 'read', 'refused', 'skipped', 'failed')",
    )
