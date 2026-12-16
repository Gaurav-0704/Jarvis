"""Memory extraction (Phase 13 slice 13.2a, #662).

``memory_cursors``: per owner and chat thread (``main`` or a task id), the
last owner message the extractor has read (its time and id) and, while a
run holds the thread, ``busy_until``. Ids and times only, no text.
``memory_settings.enabled_at``: when memory was last switched on. Only
messages from then on are extracted, so switching memory on doesn't send
the whole chat history to the model.

Owner decision D14: memory is on for the install's owner (the account
made by bootstrap). New installs switch it on at bootstrap; this migration
does it for an existing install, unless the owner already has memory
settings (they chose). ``jobs.kind`` gains ``memory_extract``.

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0056"
down_revision: str | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# D14: the install's owner is the account bootstrap made (one per install;
# the bootstrap is closed once any user exists). An owner who already has
# memory settings chose, and is left alone.
SWITCH_ON_OWNER = (
    "INSERT INTO memory_settings (owner_id, enabled, enabled_at) "
    "SELECT DISTINCT a.owner_id, true, now() FROM audit_log a "
    "JOIN users u ON u.id = a.owner_id "
    "WHERE a.action = 'auth.owner.bootstrap' "
    "ON CONFLICT (owner_id) DO NOTHING"
)
_JOBS_CHECK = "ck_jobs_kind_valid"
OLD_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute', 'emergency_call', 'web_read', "
    "'peer_read', 'freebusy_answer', 'meeting_hold')"
)
NEW_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute', 'emergency_call', 'web_read', "
    "'peer_read', 'freebusy_answer', 'meeting_hold', 'memory_extract')"
)


def upgrade() -> None:
    op.create_table(
        "memory_cursors",
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("thread", sa.String(length=40), nullable=False),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_message_id", sa.UUID(), nullable=True),
        sa.Column("busy_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_memory_cursors_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("owner_id", "thread", name=op.f("pk_memory_cursors")),
    )
    op.add_column(
        "memory_settings",
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE memory_settings SET enabled_at = updated_at "
        "WHERE enabled AND enabled_at IS NULL"
    )
    op.execute(SWITCH_ON_OWNER)
    op.drop_constraint(op.f(_JOBS_CHECK), "jobs", type_="check")
    op.create_check_constraint(op.f(_JOBS_CHECK), "jobs", f"kind IN {NEW_KINDS}")


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.execute("DELETE FROM jobs WHERE kind = 'memory_extract'")
    op.drop_constraint(op.f(_JOBS_CHECK), "jobs", type_="check")
    op.create_check_constraint(op.f(_JOBS_CHECK), "jobs", f"kind IN {OLD_KINDS}")
    op.drop_column("memory_settings", "enabled_at")
    op.drop_table("memory_cursors")
