"""Federation invites: an ended invite has no key, and a live one has (#498).

``federation_pairing`` tells a live invite by ``status != 'ended'`` because
it can't filter on the sealed ``key`` column in SQL (ADR 0009).
``FederationInvite.end()`` clears the key and sets "ended" together. This
check makes that hold for every write, so a live-looking invite with no key
(which the global pairing cap would exempt, #354) can't exist.

Rows that break it are ended first: a key without "ended" is cleared, and
an invite with no key is marked ended. Both were unusable already. The
repair is idempotent: it matches only rows that break the check, so a second
run changes nothing. It logs how many rows it ended (a count only, no ids or
keys). It writes no audit entry: entries are HMAC-chained with the app's
keyring (ADR 0015), which a migration doesn't hold. The downgrade drops the
check only; it doesn't undo the repair.

Revision ID: 0048
Revises: 0047
Create Date: 2026-12-08
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0048"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Passed through op.f: the name is final. Without it the naming convention adds
# its "ck_<table>_" prefix a second time.
_NAME = "ck_federation_invites_key_matches_status"


logger = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    repaired = op.get_bind().execute(
        sa.text(
            "UPDATE federation_invites SET status = 'ended', key = NULL"
            " WHERE (status = 'ended') <> (key IS NULL)"
        )
    )
    logger.info("federation invites ended by 0048: %d", repaired.rowcount)
    op.create_check_constraint(
        op.f(_NAME), "federation_invites", "(status = 'ended') = (key IS NULL)"
    )


def downgrade() -> None:
    op.drop_constraint(op.f(_NAME), "federation_invites", type_="check")
