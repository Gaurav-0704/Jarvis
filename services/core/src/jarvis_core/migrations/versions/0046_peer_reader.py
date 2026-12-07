"""The quarantined peer-message reader's output (Phase 10 slice 4b).

``peer_messages`` gains ``read_status`` (pending, read, refused, skipped),
``reading`` (the reader's checked closed fields as JSON, sealed) and
``read_at``, plus ``read_tries`` and ``tried_at`` (model calls spent on the
message: the daily cap counts them, and a message is refused after a few).
Existing rows: a ``message`` is ``pending`` (read on the next
reader run), any other kind ``skipped``. ``jobs.kind`` gains ``peer_read``.

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute', 'emergency_call', 'web_read')"
)
NEW_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute', 'emergency_call', 'web_read', "
    "'peer_read')"
)


def upgrade() -> None:
    op.add_column(
        "peer_messages",
        sa.Column(
            "read_status", sa.String(16), server_default="pending", nullable=False
        ),
    )
    op.add_column("peer_messages", sa.Column("reading", sa.Text(), nullable=True))
    op.add_column(
        "peer_messages",
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "peer_messages",
        sa.Column("read_tries", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "peer_messages",
        sa.Column("tried_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE peer_messages SET read_status = 'skipped' WHERE kind <> 'message'"
    )
    op.create_check_constraint(
        "ck_peer_messages_read_status_valid",
        "peer_messages",
        "read_status IN ('pending', 'read', 'refused', 'skipped')",
    )
    op.create_check_constraint(
        "ck_peer_messages_reading_iff_read",
        "peer_messages",
        "(read_status = 'read') = (reading IS NOT NULL)",
    )
    op.create_index(
        "ix_peer_messages_unread",
        "peer_messages",
        ["owner_id"],
        postgresql_where=sa.text("read_status = 'pending'"),
    )
    op.drop_constraint("ck_jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_kind_valid", "jobs", f"kind IN {NEW_KINDS}")


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.execute("DELETE FROM jobs WHERE kind = 'peer_read'")
    op.drop_constraint("ck_jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_kind_valid", "jobs", f"kind IN {OLD_KINDS}")
    op.drop_index("ix_peer_messages_unread", table_name="peer_messages")
    op.drop_constraint(
        "ck_peer_messages_reading_iff_read", "peer_messages", type_="check"
    )
    op.drop_constraint(
        "ck_peer_messages_read_status_valid", "peer_messages", type_="check"
    )
    op.drop_column("peer_messages", "tried_at")
    op.drop_column("peer_messages", "read_tries")
    op.drop_column("peer_messages", "read_at")
    op.drop_column("peer_messages", "reading")
    op.drop_column("peer_messages", "read_status")
