"""The stored Gmail grant: scope checks, access tokens, losing the grant.

Transactions are short and never span a Google call (Definition of done
item 3): read what's needed, close the transaction, call Google, then write
in a new transaction that re-locks the connection row and checks it is still
the same connection (a disconnect in between wins; nothing is written back).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.db.models import GoogleConnection
from jarvis_core.google.client import (
    GMAIL_READONLY,
    GoogleAuthError,
    GoogleClient,
    GoogleError,
)
from jarvis_core.push import service as push
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref

logger = logging.getLogger(__name__)
ACTOR = "system:google"
REFRESH_MARGIN = timedelta(seconds=90)

Notify = Callable[[Session, uuid.UUID, push.Kind, datetime], None]


class NotConnectedError(LookupError):
    """The owner has no active Gmail connection."""


def scope_ok(scope: str) -> bool:
    """Exactly ``gmail.readonly`` and nothing else (CLAUDE.md rule 3). A grant
    that carries any other scope is refused, even a harmless-looking one."""
    return set(scope.split()) == {GMAIL_READONLY}


@dataclass(frozen=True)
class Access:
    """A usable access token for one connection."""

    connection_id: uuid.UUID
    token: str


def lock_connection(
    db: Session, owner_id: uuid.UUID, connection_id: uuid.UUID | None = None
) -> GoogleConnection | None:
    """The owner's connection row, locked for this transaction; ``None`` if
    gone (or replaced, when ``connection_id`` is given)."""
    row = db.scalar(
        select(GoogleConnection)
        .where(GoogleConnection.owner_id == owner_id)
        .with_for_update()
    )
    if row is None or (connection_id is not None and row.id != connection_id):
        return None
    return row


def mark_needs_reconnect(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    connection_id: uuid.UUID,
    *,
    reason: str,
    notify: Notify | None,
    now: datetime,
) -> None:
    """Google refused the grant: stop syncing, audit, tell the owner once."""
    with factory() as db, db.begin():
        row = lock_connection(db, owner_id, connection_id)
        if row is None or row.status == "needs_reconnect":
            return
        row.status = "needs_reconnect"
        row.access_token = None
        row.access_expires_at = None
        row.last_sync_outcome = "needs_reconnect"
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action="google.grant_lost",
            target=Ref.of("google_connection", connection_id),
            details={"reason": reason},
            now=now,
        )
        if notify is not None:
            notify(db, owner_id, push.Kind.GOOGLE_DISCONNECTED, now)


def access_token(
    factory: sessionmaker[Session],
    settings: Settings,
    owner_id: uuid.UUID,
    client: GoogleClient,
    *,
    notify: Notify | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Access:
    """A valid access token, refreshed if needed. Raises
    :class:`NotConnectedError` when there is no active connection, and
    :class:`GoogleAuthError` (after marking it) when Google refuses."""
    with factory() as db, db.begin():
        row = db.scalar(
            select(GoogleConnection).where(GoogleConnection.owner_id == owner_id)
        )
        if row is None or row.status != "active":
            raise NotConnectedError
        connection_id = row.id
        if (
            row.access_token
            and row.access_expires_at is not None
            and row.access_expires_at > now() + REFRESH_MARGIN
        ):
            return Access(connection_id, row.access_token)
        refresh = row.refresh_token
    if not settings.google_configured():
        raise NotConnectedError
    try:
        tokens = client.refresh(
            refresh_token=refresh,
            client_id=settings.google_client_id or "",
            client_secret=(
                settings.google_client_secret.get_secret_value()
                if settings.google_client_secret
                else ""
            ),
        )
    except GoogleAuthError:
        mark_needs_reconnect(
            factory,
            owner_id,
            connection_id,
            reason="refused",
            notify=notify,
            now=now(),
        )
        raise
    if not scope_ok(tokens.scope):
        client.revoke(tokens.access_token)
        mark_needs_reconnect(
            factory,
            owner_id,
            connection_id,
            reason="scope",
            notify=notify,
            now=now(),
        )
        raise GoogleAuthError("grant carries a scope other than gmail.readonly")
    with factory() as db, db.begin():
        row = lock_connection(db, owner_id, connection_id)
        if row is None or row.status != "active":
            raise NotConnectedError  # disconnected meanwhile: keep nothing
        row.access_token = tokens.access_token
        row.access_expires_at = now() + timedelta(seconds=max(tokens.expires_in, 0))
        if tokens.refresh_token:
            row.refresh_token = tokens.refresh_token
    return Access(connection_id, tokens.access_token)


__all__ = [
    "Access",
    "GoogleAuthError",
    "GoogleError",
    "NotConnectedError",
    "access_token",
    "lock_connection",
    "mark_needs_reconnect",
    "scope_ok",
]
