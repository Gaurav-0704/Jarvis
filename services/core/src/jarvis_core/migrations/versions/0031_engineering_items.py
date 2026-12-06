"""Engineering department (Phase 7, #209, #212): ``tasks.ceo`` may be
``engineering``, and ``engineering_items`` holds issue drafts and prompts
(title, issue body and prompt sealed). An owner-only item has no prompt.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_CEOS = "ceo IN ('personal', 'business')"
NEW_CEOS = "ceo IN ('personal', 'business', 'engineering')"


def upgrade() -> None:
    op.drop_constraint("ck_tasks_ceo_valid", "tasks", type_="check")
    op.create_check_constraint("ck_tasks_ceo_valid", "tasks", NEW_CEOS)
    op.create_table(
        "engineering_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("task_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("issue_body", sa.Text(), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=True),
        sa.Column("owner_only", sa.Boolean(), nullable=False),
        sa.Column(
            "labels",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
        sa.Column("status", sa.String(16), server_default="draft", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN ('fix', 'feature')", name="ck_engineering_items_kind_valid"
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'filed', 'discarded')",
            name="ck_engineering_items_status_valid",
        ),
        sa.CheckConstraint(
            "NOT owner_only OR prompt IS NULL",
            name="ck_engineering_items_owner_only_has_no_prompt",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_engineering_items_owner_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_engineering_items_task_id_tasks",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name="fk_engineering_items_message_id_messages",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_engineering_items"),
    )
    op.create_index("ix_engineering_items_owner_id", "engineering_items", ["owner_id"])
    op.create_index(
        "ix_engineering_items_owner_status_created",
        "engineering_items",
        ["owner_id", "status", "created_at"],
    )


def downgrade() -> None:
    # Engineering tasks have no place in the old schema; downgrades are
    # refused in staging and production (jarvis_core.migrate).
    op.drop_table("engineering_items")
    # Their tasks keep their threads (messages reference them) and become
    # personal tasks again; only their owner changes.
    op.execute("UPDATE tasks SET ceo = 'personal' WHERE ceo = 'engineering'")
    op.drop_constraint("ck_tasks_ceo_valid", "tasks", type_="check")
    op.create_check_constraint("ck_tasks_ceo_valid", "tasks", OLD_CEOS)
