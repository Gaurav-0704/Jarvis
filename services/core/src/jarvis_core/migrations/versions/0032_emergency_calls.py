"""Emergency calls (Phase 8 slice 1, ADR 0038).

* ``emergency_numbers``: the owner's own number (sealed) and its keyed hash.
* ``emergency_codes``: verification codes, hashed only.
* ``emergency_calls``: the call log, one row per call, one per finding.
* Job kind ``emergency_call``.

``approvals.mode = 'standing'`` already exists (0029).

Revision ID: 0032
Revises: 0029
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0032"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute')"
)
NEW_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval', "
    "'gmail_sync', 'email_read', 'execute', 'emergency_call')"
)


def _owner() -> sa.Column[object]:
    return sa.Column(
        "owner_id",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )


def _created() -> sa.Column[object]:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    )


def upgrade() -> None:
    op.create_table(
        "emergency_numbers",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        _owner(),
        sa.Column("number", sa.Text(), nullable=False),
        sa.Column("number_hash", sa.String(80), nullable=False),
        _created(),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_emergency_numbers_owner_id", "emergency_numbers", ["owner_id"])
    op.create_table(
        "emergency_codes",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        _owner(),
        sa.Column(
            "number_id",
            UUID(as_uuid=True),
            sa.ForeignKey("emergency_numbers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code_hash", sa.String(80), nullable=False),
        _created(),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tries", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("used_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_emergency_codes_owner_id", "emergency_codes", ["owner_id"])
    op.create_table(
        "emergency_calls",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        _owner(),
        sa.Column(
            "approval_id",
            UUID(as_uuid=True),
            sa.ForeignKey("approvals.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "number_id",
            UUID(as_uuid=True),
            sa.ForeignKey("emergency_numbers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("finding_seq", sa.BigInteger()),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("reason", sa.String(64)),
        sa.Column("provider_ref", sa.String(64)),
        _created(),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("placed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('queued', 'calling', 'placed', 'refused', 'failed')",
            name="ck_emergency_calls_status_valid",
        ),
    )
    op.create_index("ix_emergency_calls_owner_id", "emergency_calls", ["owner_id"])
    op.create_index(
        "ix_emergency_calls_owner_created",
        "emergency_calls",
        ["owner_id", "created_at"],
    )
    op.create_index(
        "uq_emergency_calls_owner_finding",
        "emergency_calls",
        ["owner_id", "finding_seq"],
        unique=True,
        postgresql_where=sa.text("finding_seq IS NOT NULL"),
    )
    op.drop_constraint("ck_jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_kind_valid", "jobs", f"kind IN {NEW_KINDS}")


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.execute("DELETE FROM jobs WHERE kind = 'emergency_call'")
    op.drop_constraint("ck_jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_kind_valid", "jobs", f"kind IN {OLD_KINDS}")
    op.drop_table("emergency_calls")
    op.drop_table("emergency_codes")
    op.drop_table("emergency_numbers")
