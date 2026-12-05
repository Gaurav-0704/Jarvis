"""Marketing drafts and stored research for the Board (#138, #141).

* ``content_drafts``: drafts the owner edits, copies or discards; title,
  audience, channel and body sealed. Nothing posts or sends them.
* ``business_results``: accepted Strategy & Research results (sealed JSON),
  so the Board can be asked about them later.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _uuid(name: str, *, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(name, postgresql.UUID(as_uuid=True), nullable=nullable)


def _now(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "content_drafts",
        _uuid("id"),
        _uuid("owner_id"),
        _uuid("task_id", nullable=True),
        _uuid("message_id", nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("audience", sa.Text(), nullable=False),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), server_default="draft", nullable=False),
        sa.Column("edited", sa.Boolean(), server_default=sa.false(), nullable=False),
        _now("created_at"),
        _now("updated_at"),
        sa.CheckConstraint(
            "kind IN ('post', 'email', 'article', 'page_copy', 'outline')",
            name="ck_content_drafts_kind_valid",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'discarded')", name="ck_content_drafts_status_valid"
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_content_drafts_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_content_drafts_task_id_tasks",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name="fk_content_drafts_message_id_messages",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_content_drafts"),
    )
    op.create_index("ix_content_drafts_owner_id", "content_drafts", ["owner_id"])
    op.create_index(
        "ix_content_drafts_owner_status_created",
        "content_drafts",
        ["owner_id", "status", "created_at"],
    )
    op.create_table(
        "business_results",
        _uuid("id"),
        _uuid("owner_id"),
        _uuid("task_id"),
        _uuid("message_id", nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        _now("created_at"),
        sa.CheckConstraint(
            "kind IN ('research')", name="ck_business_results_kind_valid"
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_business_results_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_business_results_task_id_tasks",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name="fk_business_results_message_id_messages",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_business_results"),
    )
    op.create_index("ix_business_results_owner_id", "business_results", ["owner_id"])
    op.create_index(
        "ix_business_results_task_created",
        "business_results",
        ["task_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("business_results")
    op.drop_table("content_drafts")
