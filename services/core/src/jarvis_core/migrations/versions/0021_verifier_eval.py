"""Verifier eval runs (#62), and the job kind that runs them.

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up')"
NEW_KINDS = (
    "('checklist', 'morning_brief', 'nudge', 'evening_wrap_up', 'verifier_eval')"
)


def upgrade() -> None:
    op.create_table(
        "verifier_eval_runs",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_verifier_eval_runs"),
        sa.Column(
            "owner_id",
            UUID(as_uuid=True),
            sa.ForeignKey(
                "users.id",
                ondelete="CASCADE",
                name="fk_verifier_eval_runs_owner_id_users",
            ),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(16), server_default="queued", nullable=False),
        sa.Column("fixtures_version", sa.Integer(), nullable=False),
        sa.Column("estimate_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("cost_usd", sa.Numeric(12, 6)),
        sa.Column("failure", sa.String(64)),
        sa.Column("report", JSONB()),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed')",
            name="ck_verifier_eval_runs_status_valid",
        ),
    )
    op.create_index(
        "ix_verifier_eval_runs_owner_id", "verifier_eval_runs", ["owner_id"]
    )
    op.create_index(
        "ix_verifier_eval_runs_owner_created",
        "verifier_eval_runs",
        ["owner_id", "created_at"],
    )
    op.create_index(
        "uq_verifier_eval_runs_one_active",
        "verifier_eval_runs",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.drop_constraint("ck_jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_kind_valid", "jobs", f"kind IN {NEW_KINDS}")


def downgrade() -> None:
    op.execute("DELETE FROM jobs WHERE kind = 'verifier_eval'")
    op.drop_constraint("ck_jobs_kind_valid", "jobs", type_="check")
    op.create_check_constraint("ck_jobs_kind_valid", "jobs", f"kind IN {OLD_KINDS}")
    op.drop_index("uq_verifier_eval_runs_one_active", "verifier_eval_runs")
    op.drop_index("ix_verifier_eval_runs_owner_created", "verifier_eval_runs")
    op.drop_index("ix_verifier_eval_runs_owner_id", "verifier_eval_runs")
    op.drop_table("verifier_eval_runs")
