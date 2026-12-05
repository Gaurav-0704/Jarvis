"""Google read-only (Phase 3 slice 3, ADR 0020, ADR 0021).

* ``google_connections``: one Gmail read-only grant per owner, tokens sealed.
* ``oauth_states``: pending authorizations, single use, bound to a session.
* ``email_messages``: synced INBOX emails, visible text sealed.
* ``email_items``: the quarantined reader's typed items (enums, dates, amounts).
* ``egress_blocks``: one notice per owner, day and refused host (#69).
* ``deletion_receipts``: proof of a disconnect (#164).
* Job kinds ``gmail_sync`` and ``email_read``.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval')"
)
NEW_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read')"
)


def _id() -> sa.Column[object]:
    return sa.Column("id", UUID(as_uuid=True), nullable=False)


def _owner(table: str) -> sa.Column[object]:
    return sa.Column(
        "owner_id",
        UUID(as_uuid=True),
        sa.ForeignKey(
            "users.id", ondelete="CASCADE", name=f"fk_{table}_owner_id_users"
        ),
        nullable=False,
    )


def _created() -> sa.Column[object]:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    )


def _ts(name: str, *, nullable: bool = True) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "google_connections",
        _id(),
        _owner("google_connections"),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("account_email", sa.Text(), nullable=False),
        sa.Column("refresh_token", sa.Text(), nullable=False),
        sa.Column("access_token", sa.Text(), nullable=True),
        _ts("access_expires_at"),
        sa.Column("scope", sa.String(80), nullable=False),
        sa.Column("history_id", sa.String(32), nullable=True),
        _ts("last_sync_at"),
        sa.Column("last_sync_outcome", sa.String(32), nullable=True),
        _created(),
        sa.PrimaryKeyConstraint("id", name="pk_google_connections"),
        sa.UniqueConstraint("owner_id", name="uq_google_connections_owner"),
        sa.CheckConstraint(
            "status IN ('active', 'needs_reconnect')",
            name="ck_google_connections_status_valid",
        ),
    )
    op.create_index(
        "ix_google_connections_owner_id", "google_connections", ["owner_id"]
    )

    op.create_table(
        "oauth_states",
        _id(),
        _owner("oauth_states"),
        sa.Column(
            "session_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "sessions.id",
                ondelete="CASCADE",
                name="fk_oauth_states_session_id_sessions",
            ),
            nullable=False,
        ),
        sa.Column("state_hash", sa.String(64), nullable=False),
        sa.Column("verifier", sa.Text(), nullable=False),
        _ts("expires_at", nullable=False),
        _created(),
        sa.PrimaryKeyConstraint("id", name="pk_oauth_states"),
        sa.UniqueConstraint("state_hash", name="uq_oauth_states_state_hash"),
    )
    op.create_index("ix_oauth_states_owner_id", "oauth_states", ["owner_id"])

    op.create_table(
        "email_messages",
        _id(),
        _owner("email_messages"),
        sa.Column("gmail_id", sa.String(32), nullable=False),
        sa.Column("thread_id", sa.String(32), nullable=False),
        _ts("received_at", nullable=False),
        sa.Column("sender", sa.Text(), nullable=False),
        sa.Column("sender_domain", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("flags", JSONB(), nullable=False),
        sa.Column(
            "read_status", sa.String(16), nullable=False, server_default="pending"
        ),
        _ts("read_at"),
        _created(),
        sa.PrimaryKeyConstraint("id", name="pk_email_messages"),
        sa.UniqueConstraint(
            "owner_id", "gmail_id", name="uq_email_messages_owner_gmail"
        ),
        sa.CheckConstraint(
            "read_status IN ('pending', 'read', 'skipped', 'failed')",
            name="ck_email_messages_read_valid",
        ),
    )
    op.create_index("ix_email_messages_owner_id", "email_messages", ["owner_id"])
    op.create_index(
        "ix_email_messages_owner_read", "email_messages", ["owner_id", "read_status"]
    )

    op.create_table(
        "email_items",
        _id(),
        _owner("email_items"),
        sa.Column(
            "email_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "email_messages.id",
                ondelete="CASCADE",
                name="fk_email_items_email_id_email_messages",
            ),
            nullable=False,
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("on_date", sa.Date(), nullable=True),
        sa.Column("at_time", sa.String(5), nullable=True),
        sa.Column("amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        _created(),
        sa.PrimaryKeyConstraint("id", name="pk_email_items"),
        sa.CheckConstraint(
            "kind IN ('bill', 'meeting', 'order', 'deadline')",
            name="ck_email_items_kind_valid",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'done', 'dismissed')",
            name="ck_email_items_status_valid",
        ),
        sa.CheckConstraint(
            "currency IS NULL OR currency IN ('USD', 'EUR', 'GBP', 'CAD', 'AUD', "
            "'INR', 'JPY', 'CHF')",
            name="ck_email_items_currency_valid",
        ),
    )
    op.create_index("ix_email_items_owner_id", "email_items", ["owner_id"])
    op.create_index("ix_email_items_email_id", "email_items", ["email_id"])
    op.create_index(
        "ix_email_items_owner_status", "email_items", ["owner_id", "status"]
    )

    op.create_table(
        "egress_blocks",
        _id(),
        _owner("egress_blocks"),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("host_digest", sa.String(64), nullable=False),
        _created(),
        sa.PrimaryKeyConstraint("id", name="pk_egress_blocks"),
        sa.UniqueConstraint(
            "owner_id", "day", "host_digest", name="uq_egress_blocks_owner_day_host"
        ),
    )
    op.create_index("ix_egress_blocks_owner_id", "egress_blocks", ["owner_id"])

    op.create_table(
        "deletion_receipts",
        _id(),
        _owner("deletion_receipts"),
        sa.Column("service", sa.String(16), nullable=False),
        sa.Column("counts", JSONB(), nullable=False),
        sa.Column("revocation", sa.String(16), nullable=False),
        sa.Column("audit_seq", sa.BigInteger(), nullable=False),
        sa.Column("audit_hash", sa.String(64), nullable=False),
        _created(),
        sa.PrimaryKeyConstraint("id", name="pk_deletion_receipts"),
        sa.CheckConstraint(
            "service IN ('google')", name="ck_deletion_receipts_service_valid"
        ),
        sa.CheckConstraint(
            "revocation IN ('revoked', 'failed', 'not_configured')",
            name="ck_deletion_receipts_revocation_valid",
        ),
    )
    op.create_index("ix_deletion_receipts_owner_id", "deletion_receipts", ["owner_id"])

    op.drop_constraint("ck_jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_kind_valid", "jobs", f"kind IN {NEW_KINDS}")


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.execute("DELETE FROM jobs WHERE kind IN ('gmail_sync', 'email_read')")
    op.drop_constraint("ck_jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_kind_valid", "jobs", f"kind IN {OLD_KINDS}")
    op.execute("DELETE FROM checklist_items WHERE ref LIKE 'email_item:%'")
    for table in (
        "deletion_receipts",
        "egress_blocks",
        "email_items",
        "email_messages",
        "oauth_states",
        "google_connections",
    ):
        op.drop_table(table)
