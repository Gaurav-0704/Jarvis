"""Revoke sessions from before session binding (#117).

Sessions made before migration 0024 (#17, ADR 0016) have no key bound
(``jkt`` empty). Code already refuses them, but they were still stored as
live. This sweep marks each one revoked, and writes one audit entry per
owner with the count only. It runs with the periodic sweep; once there are
none left it changes nothing, so running it again is a no-op. New sessions
are always bound, so none appear after the first run.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select, update

from jarvis_core import audit
from jarvis_core.db.models import AuthSession
from jarvis_guardian.dlp import Ref

ACTION = "auth.sessions.revoke_unbound"
# Empty counts as unbound too, as in authenticate() (`not session.jkt`).
_UNBOUND = or_(AuthSession.jkt.is_(None), AuthSession.jkt == "")
REASON = "no key bound (made before session binding)"


def revoke_unbound_sessions(
    factory: Any, now: datetime | None = None
) -> dict[uuid.UUID, int]:
    """Mark every unbound, unrevoked session revoked. Returns how many per
    owner (empty when there were none)."""
    at = now or datetime.now(UTC)
    with factory() as db:
        owners = list(
            db.scalars(
                select(AuthSession.owner_id)
                .where(_UNBOUND, AuthSession.revoked_at.is_(None))
                .distinct()
            )
        )
    revoked: dict[uuid.UUID, int] = {}
    for owner_id in owners:
        # One transaction per owner: the revocation and its audit entry land
        # together, and one owner's failure doesn't hold up the others.
        with factory() as db, db.begin():
            ids = list(
                db.scalars(
                    update(AuthSession)
                    .where(
                        AuthSession.owner_id == owner_id,
                        _UNBOUND,
                        AuthSession.revoked_at.is_(None),
                    )
                    .values(revoked_at=at)
                    .returning(AuthSession.id)
                )
            )
            if not ids:
                continue
            audit.append(
                db,
                owner_id=owner_id,
                actor="system",
                action=ACTION,
                target=Ref.of("owner", owner_id),
                details={"count": len(ids), "reason": REASON},
                now=at,
            )
        revoked[owner_id] = len(ids)
    return revoked
