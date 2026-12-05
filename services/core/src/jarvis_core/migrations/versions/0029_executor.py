"""Signed approvals and the executor (Phase 3 slice 4, ADR 0022, #70).

* ``approvals``: the canonical payload (sealed), its hash, a nonce, the mode
  (``once``; ``standing`` reserved for Phase 8), the source ref, the stored
  passkey assertion and device, and the executor's status fields.
* ``outbound_events``: the rate-limit ledger (#70).
* ``settings.outbound_stopped``: "stop all outbound" (#70).
* ``google_connections.calendar_id`` and wider ``scope`` columns.
* ``oauth_states.scope``: the exact scope set an authorization asks for.
* Job kind ``execute``.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read')"
)
NEW_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute')"
)


def upgrade() -> None:
    op.add_column("approvals", sa.Column("payload", sa.Text(), nullable=True))
    op.add_column("approvals", sa.Column("payload_hash", sa.String(64), nullable=True))
    op.add_column("approvals", sa.Column("nonce", sa.String(32), nullable=True))
    op.add_column(
        "approvals",
        sa.Column("mode", sa.String(16), nullable=False, server_default="once"),
    )
    op.add_column("approvals", sa.Column("source_ref", sa.String(80), nullable=True))
    op.add_column("approvals", sa.Column("assertion", JSONB(), nullable=True))
    op.add_column(
        "approvals",
        sa.Column(
            "device_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "devices.id", ondelete="SET NULL", name="fk_approvals_device_id_devices"
            ),
            nullable=True,
        ),
    )
    op.add_column(
        "approvals",
        sa.Column("exec_status", sa.String(16), nullable=False, server_default="none"),
    )
    op.add_column(
        "approvals",
        sa.Column("exec_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "approvals", sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("approvals", sa.Column("exec_ref", sa.String(128), nullable=True))
    op.add_column("approvals", sa.Column("exec_error", sa.String(64), nullable=True))
    op.create_check_constraint(
        "ck_approvals_exec_status_valid",
        "approvals",
        "exec_status IN ('none', 'executing', 'executed', 'failed', 'refused')",
    )
    op.create_check_constraint(
        "ck_approvals_mode_valid", "approvals", "mode IN ('once', 'standing')"
    )

    op.create_table(
        "outbound_events",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column(
            "owner_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id", ondelete="CASCADE", name="fk_outbound_events_owner_id_users"
            ),
            nullable=False,
        ),
        sa.Column(
            "approval_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "approvals.id",
                ondelete="SET NULL",
                name="fk_outbound_events_approval_id_approvals",
            ),
            nullable=True,
        ),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("recipient_digest", sa.String(64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_outbound_events"),
    )
    op.create_index("ix_outbound_events_owner_id", "outbound_events", ["owner_id"])
    op.create_index(
        "ix_outbound_events_owner_at", "outbound_events", ["owner_id", "created_at"]
    )

    op.add_column(
        "settings",
        sa.Column(
            "outbound_stopped", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column(
        "google_connections", sa.Column("calendar_id", sa.String(255), nullable=True)
    )
    op.add_column("email_messages", sa.Column("message_id", sa.Text(), nullable=True))
    op.alter_column(
        "google_connections",
        "scope",
        type_=sa.String(400),
        existing_type=sa.String(80),
        existing_nullable=False,
    )
    op.add_column(
        "oauth_states",
        sa.Column("scope", sa.String(400), nullable=False, server_default=""),
    )
    op.drop_constraint("ck_jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_kind_valid", "jobs", f"kind IN {NEW_KINDS}")


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.execute("DELETE FROM jobs WHERE kind = 'execute'")
    op.drop_constraint("ck_jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_kind_valid", "jobs", f"kind IN {OLD_KINDS}")
    op.drop_column("oauth_states", "scope")
    op.alter_column(
        "google_connections",
        "scope",
        type_=sa.String(80),
        existing_type=sa.String(400),
        existing_nullable=False,
    )
    op.drop_column("email_messages", "message_id")
    op.drop_column("google_connections", "calendar_id")
    op.drop_column("settings", "outbound_stopped")
    op.drop_table("outbound_events")
    op.drop_constraint("ck_approvals_mode_valid", "approvals", type_="check")
    op.drop_constraint("ck_approvals_exec_status_valid", "approvals", type_="check")
    for column in (
        "exec_error",
        "exec_ref",
        "executed_at",
        "exec_started_at",
        "exec_status",
        "device_id",
        "assertion",
        "source_ref",
        "mode",
        "nonce",
        "payload_hash",
        "payload",
    ):
        op.drop_column("approvals", column)
