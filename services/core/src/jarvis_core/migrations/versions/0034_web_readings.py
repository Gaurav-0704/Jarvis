"""The quarantined web reader's output (Phase 5 slice 3b, #149, ADR 0029).

``web_pages`` gains ``read_status`` (pending, read, refused, skipped,
failed), ``reading`` (the checked claims and exact quotes as JSON, sealed),
``read_error`` (why the reader never ran) and ``read_at``. Existing
rows: a fetched page is ``pending``, a failed one ``skipped``.
``jobs.kind`` gains ``web_read``.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute', 'emergency_call')"
)
NEW_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute', 'emergency_call', 'web_read')"
)


def upgrade() -> None:
    op.add_column(
        "web_pages",
        sa.Column(
            "read_status", sa.String(16), server_default="pending", nullable=False
        ),
    )
    op.add_column("web_pages", sa.Column("reading", sa.Text(), nullable=True))
    op.add_column("web_pages", sa.Column("read_error", sa.String(32), nullable=True))
    op.add_column(
        "web_pages", sa.Column("read_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.execute("UPDATE web_pages SET read_status = 'skipped' WHERE status = 'failed'")
    op.create_check_constraint(
        "ck_web_pages_read_status_valid",
        "web_pages",
        "read_status IN ('pending', 'read', 'refused', 'skipped', 'failed')",
    )
    op.create_check_constraint(
        "ck_web_pages_reading_iff_read",
        "web_pages",
        "(read_status = 'read') = (reading IS NOT NULL)",
    )
    op.drop_constraint("ck_jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_kind_valid", "jobs", f"kind IN {NEW_KINDS}")


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.execute("DELETE FROM jobs WHERE kind = 'web_read'")
    op.drop_constraint("ck_jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_kind_valid", "jobs", f"kind IN {OLD_KINDS}")
    op.drop_constraint("ck_web_pages_reading_iff_read", "web_pages", type_="check")
    op.drop_constraint("ck_web_pages_read_status_valid", "web_pages", type_="check")
    op.drop_column("web_pages", "read_at")
    op.drop_column("web_pages", "read_error")
    op.drop_column("web_pages", "reading")
    op.drop_column("web_pages", "read_status")
