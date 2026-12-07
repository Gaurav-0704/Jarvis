"""Merge the two migration heads 0040 and 0041 (#359).

#352 (0040, federation pairing) and #357 (0041, email reading settings)
merged on the same evening. 0041 still named 0037 as its parent, so main
had two heads and ``upgrade head`` refused to run. Migrations already on
main are never edited (infra/scripts/check_migrations.py), so this empty
merge revision joins the two branches. They touch different tables, so
their order does not matter. No schema change.

Revision ID: 0042
Revises: 0040, 0041
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0042"
down_revision: str | Sequence[str] | None = ("0040", "0041")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Nothing to do: this revision only joins two heads."""


def downgrade() -> None:
    """Nothing to do: this revision only joins two heads."""
