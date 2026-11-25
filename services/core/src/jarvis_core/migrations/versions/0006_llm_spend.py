"""Model spend ledger and budget alerts (#49).

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-23
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

USD = sa.Numeric(12, 6)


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


def upgrade() -> None:
    op.create_table(
        "llm_usage",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_llm_usage"),
        _owner("llm_usage"),
        _created(),
        sa.Column("settled_at", sa.DateTime(timezone=True)),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reserved_usd", USD, nullable=False),
        sa.Column("cost_usd", USD),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "cache_write_5m_tokens", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column(
            "cache_write_1h_tokens", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column(
            "cache_read_tokens", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.CheckConstraint(
            "status IN ('reserved', 'settled', 'released')",
            name="ck_llm_usage_status",
        ),
        sa.CheckConstraint(
            "reserved_usd >= 0", name="ck_llm_usage_reserved_non_negative"
        ),
        sa.CheckConstraint(
            "cost_usd IS NULL OR cost_usd >= 0",
            name="ck_llm_usage_cost_non_negative",
        ),
    )
    op.create_index("ix_llm_usage_owner_id", "llm_usage", ["owner_id"])
    op.create_index(
        "ix_llm_usage_owner_created", "llm_usage", ["owner_id", "created_at"]
    )

    op.create_table(
        "llm_budget_alerts",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_llm_budget_alerts"),
        _owner("llm_budget_alerts"),
        sa.Column("period", sa.String(8), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("level", sa.String(8), nullable=False),
        _created(),
        sa.CheckConstraint(
            "period IN ('day', 'month')", name="ck_llm_budget_alerts_period"
        ),
        sa.CheckConstraint(
            "level IN ('warn', 'stop')", name="ck_llm_budget_alerts_level"
        ),
        sa.UniqueConstraint(
            "owner_id",
            "period",
            "period_start",
            "level",
            name="uq_llm_budget_alerts_once",
        ),
    )
    op.create_index("ix_llm_budget_alerts_owner_id", "llm_budget_alerts", ["owner_id"])


def downgrade() -> None:
    op.drop_table("llm_budget_alerts")
    op.drop_table("llm_usage")
