"""The owner's email reading limit, and the check-on-open debounce (#349, #351).

``settings.email_daily_limit``: emails the reader may read per day, 0 to
200, 0 pausing reading (default 40). The server's
``JARVIS_GMAIL_READER_DAILY_CAP`` stays the ceiling above it.
``settings.email_checked_at``: when the app last asked for an email check
on open; the server allows one every 2 minutes per owner.
``email_messages.categories_checked``: whether the Gmail category of a
stored email is known (#350). Rows stored before this revision and still
pending are marked unchecked; the sync job looks their labels up once and
marks Promotions and Social ``skipped``; the reader reads only checked rows.

0038 to 0040 are taken by other open work; the coordinator orders them at
merge.

Revision ID: 0041
Revises: 0037
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0041"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "settings",
        sa.Column(
            "email_daily_limit", sa.Integer(), server_default="40", nullable=False
        ),
    )
    op.add_column(
        "settings",
        sa.Column("email_checked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ck_settings_email_daily_limit_valid",
        "settings",
        "email_daily_limit BETWEEN 0 AND 200",
    )
    # New rows are stored with their labels: checked. Rows still waiting for
    # the reader were stored without them: unchecked until the sync job looks.
    op.add_column(
        "email_messages",
        sa.Column(
            "categories_checked",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
    )
    op.add_column(
        "email_messages",
        sa.Column("category_lookups", sa.Integer(), server_default="0", nullable=False),
    )
    op.execute(
        "UPDATE email_messages SET categories_checked = false"
        " WHERE read_status = 'pending'"
    )


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.drop_column("email_messages", "category_lookups")
    op.drop_column("email_messages", "categories_checked")
    op.drop_constraint("ck_settings_email_daily_limit_valid", "settings", type_="check")
    op.drop_column("settings", "email_checked_at")
    op.drop_column("settings", "email_daily_limit")
