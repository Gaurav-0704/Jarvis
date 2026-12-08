"""Federation invites: an ended invite has no key, and a live one has (#498).

``federation_pairing`` tells a live invite by ``status != 'ended'`` because
it can't filter on the sealed ``key`` column in SQL (ADR 0009).
``FederationInvite.end()`` clears the key and sets "ended" together. This
check makes that hold for every write, so a live-looking invite with no key
(which the global pairing cap would exempt, #354) can't exist.

Rows that break it are ended first: a key without "ended" is cleared, and
an invite with no key is marked ended. Both were unusable already. The
downgrade drops the check only; it doesn't undo that repair.

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Passed through op.f: the name is final. Without it the naming convention adds
# its "ck_<table>_" prefix a second time.
_NAME = "ck_federation_invites_key_matches_status"


def upgrade() -> None:
    op.execute(
        "UPDATE federation_invites SET status = 'ended', key = NULL"
        " WHERE (status = 'ended') <> (key IS NULL)"
    )
    op.create_check_constraint(
        op.f(_NAME), "federation_invites", "(status = 'ended') = (key IS NULL)"
    )


def downgrade() -> None:
    op.drop_constraint(op.f(_NAME), "federation_invites", type_="check")
