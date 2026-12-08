"""Task runs: an explicit outcome and the note that ended the run (#392).

* ``outcome``: how a finished run ended, set by code when it closes:
  ``answered`` (it ran to its answer), ``stopped`` (it ended early) or
  ``failed``. Null while running, and for runs closed before this revision.
* ``note_id``: the system message that ended a stopped or failed run, if
  one was left. The app's turn state (``GET /tasks/{id}/turn``) reads these
  instead of guessing from the thread's last message.

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("task_runs", sa.Column("outcome", sa.String(16), nullable=True))
    op.create_check_constraint(
        "ck_task_runs_outcome_valid",
        "task_runs",
        "outcome IS NULL OR outcome IN ('answered', 'stopped', 'failed')",
    )
    op.add_column("task_runs", sa.Column("note_id", UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "fk_task_runs_note_id_messages",
        "task_runs",
        "messages",
        ["note_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_task_runs_note_id", "task_runs", ["note_id"])


def downgrade() -> None:
    # Downgrades are refused in staging and production (jarvis_core.migrate).
    op.drop_index("ix_task_runs_note_id", table_name="task_runs")
    op.drop_constraint("fk_task_runs_note_id_messages", "task_runs", type_="foreignkey")
    op.drop_column("task_runs", "note_id")
    op.drop_constraint("ck_task_runs_outcome_valid", "task_runs", type_="check")
    op.drop_column("task_runs", "outcome")
