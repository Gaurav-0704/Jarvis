"""Federation in the core (Phase 10 slice 1, ADR 0034).

* The public agent card at ``/.well-known/agent-card.json``: fixed metadata
  from :mod:`jarvis_federation.card`, served only while
  ``JARVIS_FEDERATION_ORIGIN`` is set (404 otherwise), without a session,
  rate-limited.
* Identity storage: each user's keys, private parts sealed (ADR 0009).
* :class:`DbReplayGuard`: seen message ids in the database, so a replay is
  refused across restarts too.

Nothing here sends anything: only the executor sends (rule 1), from slice 2.
"""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.auth.ratelimit import FEDERATION_CARD, rate_limited
from jarvis_core.db.models import FederationIdentity, FederationSeenMessage
from jarvis_core.settings import Settings
from jarvis_federation.card import CARD_PATH, agent_card
from jarvis_federation.keys import Identity, PublicIdentity

router = APIRouter()


@router.get(CARD_PATH, dependencies=[Depends(rate_limited(FEDERATION_CARD))])
def agent_card_route(request: Request) -> JSONResponse:
    """The public agent card (A2A 1.0.0). Fixed text: no name, key or user
    list (D4). 404 while federation has no origin, so an instance that never
    turned it on doesn't advertise anything."""
    settings: Settings = request.app.state.settings
    if settings.federation_origin is None or not on_federation_host(
        request, settings.federation_origin
    ):
        # Not on the federation host (the app's own name, a direct address):
        # 404, so the card doesn't name the federation node to whoever asks
        # another host.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    return JSONResponse(
        agent_card(settings.federation_origin),
        headers={"Cache-Control": "public, max-age=300"},
    )


def on_federation_host(request: Request, origin: str) -> bool:
    """Whether the request's Host header names the federation origin's host
    (port 443 or none), compared case-insensitively."""
    want = (urlsplit(origin).hostname or "").lower()
    host = request.headers.get("host", "").strip().lower()
    if host.endswith(":443"):
        host = host[: -len(":443")]
    return bool(want) and host == want


# --- identity storage --------------------------------------------------------------


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def identity_for(db: Session, owner_id: uuid.UUID) -> Identity | None:
    """The owner's identity, or None before federation was first used."""
    row = db.scalar(
        select(FederationIdentity).where(FederationIdentity.owner_id == owner_id)
    )
    if row is None:
        return None
    identity = Identity(
        base64.b64decode(row.signing_private), base64.b64decode(row.encryption_private)
    )
    # The stored public half must match the sealed private half.
    if identity.public != PublicIdentity(row.signing_public, row.encryption_public):
        msg = "federation identity: stored public keys don't match"
        raise RuntimeError(msg)
    return identity


def ensure_identity(db: Session, owner_id: uuid.UUID) -> Identity:
    """The owner's identity, made on first use. The caller commits.

    Two first uses at once: the second insert hits the unique owner, its
    savepoint is rolled back, and it returns the identity the first made."""
    existing = identity_for(db, owner_id)
    if existing is not None:
        return existing
    identity = Identity.generate()
    public = identity.public
    try:
        with db.begin_nested():
            db.add(
                FederationIdentity(
                    owner_id=owner_id,
                    signing_private=_b64(identity.signing_private),
                    encryption_private=_b64(identity.encryption_private),
                    signing_public=public.signing,
                    encryption_public=public.encryption,
                    fingerprint=public.fingerprint,
                )
            )
    except IntegrityError:
        winner = identity_for(db, owner_id)
        if winner is None:  # pragma: no cover - the conflict was something else
            raise
        return winner
    return identity


# --- replay ---------------------------------------------------------------------------


class DbReplayGuard:
    """Seen message ids for one owner, in the database (ADR 0034 decision 2).

    ``remember`` inserts the id; a conflict means it was seen before. Runs in
    the caller's transaction."""

    def __init__(self, db: Session, owner_id: uuid.UUID) -> None:
        self._db = db
        self._owner_id = owner_id

    def remember(self, sender: str, msg_id: str, expires_at: int) -> bool:
        stmt = (
            pg_insert(FederationSeenMessage)
            .values(
                id=uuid.uuid4(),
                owner_id=self._owner_id,
                sender=sender,
                msg_id=msg_id,
                expires_at=datetime.fromtimestamp(expires_at, UTC),
            )
            .on_conflict_do_nothing(constraint="uq_federation_seen")
            .returning(FederationSeenMessage.id)
        )
        return self._db.execute(stmt).first() is not None


def purge_seen(db: Session, now: datetime) -> int:
    """Delete expired seen ids (all owners); returns how many."""
    result: Any = db.execute(
        delete(FederationSeenMessage).where(FederationSeenMessage.expires_at <= now)
    )
    return int(result.rowcount or 0)


def purge_expired_seen(factory: sessionmaker[Session]) -> int:
    """The periodic sweep (#303): drop seen ids past their expiry."""
    with factory() as db, db.begin():
        return purge_seen(db, datetime.now(UTC))


def stage_next_identity(db: Session, owner_id: uuid.UUID) -> Identity:
    """The keys a rotation moves to, stored sealed before any peer is told
    (#302 review): a retry after a crash reuses them, so peers that already
    switched still match. Made once; returned again until the swap."""
    row = db.scalar(
        select(FederationIdentity)
        .where(FederationIdentity.owner_id == owner_id)
        .with_for_update()
    )
    if row is None:
        msg = "no federation identity to rotate"
        raise RuntimeError(msg)
    if row.next_signing_private and row.next_encryption_private:
        return Identity(
            base64.b64decode(row.next_signing_private),
            base64.b64decode(row.next_encryption_private),
        )
    new = Identity.generate()
    row.next_signing_private = _b64(new.signing_private)
    row.next_encryption_private = _b64(new.encryption_private)
    return new


def replace_identity(db: Session, owner_id: uuid.UUID, new: Identity) -> None:
    """Swap the owner's keys for ``new`` after a rotation (D3). The caller
    has already told the peers, under a signed approval."""
    row = db.scalar(
        select(FederationIdentity)
        .where(FederationIdentity.owner_id == owner_id)
        .with_for_update()
    )
    if row is None:
        msg = "no federation identity to replace"
        raise RuntimeError(msg)
    public = new.public
    row.signing_private = _b64(new.signing_private)
    row.encryption_private = _b64(new.encryption_private)
    row.signing_public = public.signing
    row.encryption_public = public.encryption
    row.fingerprint = public.fingerprint
    row.next_signing_private = None
    row.next_encryption_private = None
