"""Meeting requests between paired assistants (Phase 10 slice 4d, D8).

``federation_meetings``: one row per meeting request, sent or received. A
hold on the owner's own Jarvis calendar follows only a signed approval on
each side. Times and codes only. ``jobs.kind`` gains ``meeting_hold``.

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JOBS_CHECK = "ck_jobs_kind_valid"
OLD_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute', 'emergency_call', 'web_read', "
    "'peer_read', 'freebusy_answer')"
)
NEW_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute', 'emergency_call', 'web_read', "
    "'peer_read', 'freebusy_answer', 'meeting_hold')"
)


def upgrade() -> None:
    op.create_table(
        "federation_meetings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("peer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), server_default="open", nullable=False),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column("msg_id", sa.String(32), nullable=False),
        sa.Column("request_approval_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("replied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("event_ref", sa.String(128), nullable=True),
        sa.CheckConstraint(
            "role IN ('sent', 'received')",
            name=op.f("ck_federation_meetings_role_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('open', 'answering', 'accepted', 'declined', 'cancelled', "
            "'holding', 'held', 'failed')",
            name=op.f("ck_federation_meetings_status_valid"),
        ),
        sa.CheckConstraint(
            "ends_at > starts_at",
            name=op.f("ck_federation_meetings_ends_after_start"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_federation_meetings_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["peer_id"],
            ["federation_peers.id"],
            name="fk_federation_meetings_peer_id_federation_peers",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["request_approval_id"],
            ["approvals.id"],
            name="fk_federation_meetings_request_approval_id_approvals",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["peer_messages.id"],
            name="fk_federation_meetings_message_id_peer_messages",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_federation_meetings"),
        sa.UniqueConstraint(
            "owner_id", "peer_id", "msg_id", name="uq_federation_meeting"
        ),
    )
    op.create_index(
        "ix_federation_meetings_owner_id", "federation_meetings", ["owner_id"]
    )
    op.create_index(
        "ix_federation_meetings_owner_peer_created",
        "federation_meetings",
        ["owner_id", "peer_id", "created_at"],
    )
    op.create_index(
        "ix_federation_meetings_status_started",
        "federation_meetings",
        ["status", "started_at"],
    )
    op.drop_constraint(op.f(_JOBS_CHECK), "jobs", type_="check")
    op.create_check_constraint(op.f(_JOBS_CHECK), "jobs", f"kind IN {NEW_KINDS}")


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.execute("DELETE FROM jobs WHERE kind = 'meeting_hold'")
    op.drop_constraint(op.f(_JOBS_CHECK), "jobs", type_="check")
    op.create_check_constraint(op.f(_JOBS_CHECK), "jobs", f"kind IN {OLD_KINDS}")
    op.drop_index("ix_federation_meetings_status_started", "federation_meetings")
    op.drop_index("ix_federation_meetings_owner_peer_created", "federation_meetings")
    op.drop_index("ix_federation_meetings_owner_id", "federation_meetings")
    op.drop_table("federation_meetings")
