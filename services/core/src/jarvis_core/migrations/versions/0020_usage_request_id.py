"""Keep the provider request id on each settled call (#63).

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "llm_usage", sa.Column("provider_request_id", sa.String(128), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("llm_usage", "provider_request_id")
