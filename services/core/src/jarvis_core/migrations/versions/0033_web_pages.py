"""Web research pages (Phase 5 slice 3, #147, #99, ADR 0028).

``web_pages``: one row per page of an executed ``web.fetch`` approval,
written by the executor only. URL and visible text sealed; hidden text is
never stored (only counted in ``flags``). A failed page has an error code
and no text.

Revision ID: 0033
Revises: 0030
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0033"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _uuid(name: str, *, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(name, postgresql.UUID(as_uuid=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "web_pages",
        _uuid("id"),
        _uuid("owner_id"),
        _uuid("approval_id"),
        _uuid("task_id", nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error", sa.String(32), nullable=True),
        sa.Column("content_type", sa.String(8), nullable=True),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("chars", sa.Integer(), nullable=False),
        sa.Column("flags", postgresql.JSONB(), nullable=False),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('fetched', 'failed')", name="ck_web_pages_status_valid"
        ),
        sa.CheckConstraint(
            "content_type IS NULL OR content_type IN ('html', 'text')",
            name="ck_web_pages_content_type_valid",
        ),
        sa.CheckConstraint(
            "position >= 0 AND position < 5", name="ck_web_pages_position_range"
        ),
        sa.CheckConstraint(
            "(status = 'fetched') = (text IS NOT NULL)",
            name="ck_web_pages_text_iff_fetched",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_web_pages_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["approval_id"],
            ["approvals.id"],
            name="fk_web_pages_approval_id_approvals",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_web_pages_task_id_tasks",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_web_pages"),
        sa.UniqueConstraint(
            "approval_id", "position", name="uq_web_pages_approval_pos"
        ),
    )
    op.create_index("ix_web_pages_owner_id", "web_pages", ["owner_id"])
    op.create_index(
        "ix_web_pages_owner_fetched", "web_pages", ["owner_id", "fetched_at"]
    )


def downgrade() -> None:
    op.drop_table("web_pages")
