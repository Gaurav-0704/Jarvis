"""Free/busy answers (Phase 10 slice 4c, D7).

``freebusy_answers``: one row per free/busy query a peer sent, queued by the
inbox and sent (or refused) by the executor under the owner's standing
approval for that peer. Ids and codes only. ``jobs.kind`` gains
``freebusy_answer``.

Revision ID: 0050
Revises: 0049
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0050"
down_revision: str | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JOBS_CHECK = "ck_jobs_kind_valid"
OLD_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute', 'emergency_call', 'web_read', "
    "'peer_read')"
)
NEW_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute', 'emergency_call', 'web_read', "
    "'peer_read', 'freebusy_answer')"
)


def upgrade() -> None:
    op.create_table(
        "freebusy_answers",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("peer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("query_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("approval_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(16), server_default="queued", nullable=False),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'sending', 'sent', 'refused', 'failed')",
            name=op.f("ck_freebusy_answers_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_freebusy_answers_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["peer_id"],
            ["federation_peers.id"],
            name="fk_freebusy_answers_peer_id_federation_peers",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["query_id"],
            ["peer_messages.id"],
            name="fk_freebusy_answers_query_id_peer_messages",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["approval_id"],
            ["approvals.id"],
            name="fk_freebusy_answers_approval_id_approvals",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_freebusy_answers"),
        sa.UniqueConstraint("query_id", name="uq_freebusy_answers_query"),
    )
    op.create_index("ix_freebusy_answers_owner_id", "freebusy_answers", ["owner_id"])
    op.create_index(
        "ix_freebusy_answers_owner_peer_created",
        "freebusy_answers",
        ["owner_id", "peer_id", "created_at"],
    )
    op.create_index(
        "ix_freebusy_answers_status_started",
        "freebusy_answers",
        ["status", "started_at"],
    )
    op.drop_constraint(op.f(_JOBS_CHECK), "jobs", type_="check")
    op.create_check_constraint(op.f(_JOBS_CHECK), "jobs", f"kind IN {NEW_KINDS}")


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.execute("DELETE FROM jobs WHERE kind = 'freebusy_answer'")
    op.drop_constraint(op.f(_JOBS_CHECK), "jobs", type_="check")
    op.create_check_constraint(op.f(_JOBS_CHECK), "jobs", f"kind IN {OLD_KINDS}")
    op.drop_index("ix_freebusy_answers_status_started", "freebusy_answers")
    op.drop_index("ix_freebusy_answers_owner_peer_created", "freebusy_answers")
    op.drop_index("ix_freebusy_answers_owner_id", "freebusy_answers")
    op.drop_table("freebusy_answers")
