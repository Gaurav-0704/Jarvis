"""Connecting Gmail read-only (#161, ADR 0021).

Authorization code flow with PKCE (S256) and a one-time ``state``:

1. ``start``: the signed-in owner (with a recent passkey proof) asks to
   connect. A random state and PKCE verifier are made; the state's hash and
   the sealed verifier are stored for 10 minutes, bound to the owner **and
   the session** that asked. The app opens Google's consent page.
2. Google sends the browser back to the app's own callback page (a static
   page under ``/app``; no new public route, rule 13). The app posts the code
   and state to ``finish`` with its session and proof.
3. ``finish``: the state must exist, be unexpired, belong to this owner and
   this session; it is spent first, whatever happens next. The code is
   exchanged with the verifier. The grant must be exactly
   ``gmail.readonly`` with a refresh token, or it is revoked and refused.

A second Google account can't silently replace the first: the owner must
disconnect (which deletes everything) before connecting another one.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit, jobs
from jarvis_core.db.models import GoogleConnection, OAuthState
from jarvis_core.google.client import (
    GMAIL_READONLY,
    GoogleAuthError,
    GoogleClient,
    GoogleError,
    auth_url,
)
from jarvis_core.google.connection import (
    ALLOWED_SCOPES,
    mark_needs_reconnect,
    scope_ok,
)
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref

logger = logging.getLogger(__name__)

STATE_TTL = timedelta(minutes=10)
MAX_OPEN_STATES = 5
_STATE = re.compile(r"[A-Za-z0-9_-]{43}")
_CODE = re.compile(r"[\x21-\x7e]{10,1024}")


class ConnectError(ValueError):
    """The connect request can't go on. ``code`` is a stable error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _hash(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _client_secret(settings: Settings) -> str:
    secret = settings.google_client_secret
    return secret.get_secret_value() if secret is not None else ""


def start(
    db: Session,
    settings: Settings,
    *,
    owner_id: uuid.UUID,
    session_id: uuid.UUID,
    actor: str,
    scope: str = GMAIL_READONLY,
    now: datetime | None = None,
) -> str:
    """Make a one-time state and return Google's consent URL for exactly
    ``scope`` (see :func:`connection.requested_scope`)."""
    if not set(scope.split()) <= ALLOWED_SCOPES or GMAIL_READONLY not in scope:
        raise ConnectError("invalid_scope")
    if not settings.google_configured():
        raise ConnectError("google_not_configured")
    at = now or datetime.now(UTC)
    db.execute(
        delete(OAuthState).where(
            OAuthState.owner_id == owner_id, OAuthState.expires_at <= at
        )
    )
    open_ids = db.scalars(
        select(OAuthState.id)
        .where(OAuthState.owner_id == owner_id)
        .order_by(OAuthState.created_at.desc())
    ).all()
    if len(open_ids) >= MAX_OPEN_STATES:
        db.execute(
            delete(OAuthState).where(OAuthState.id.in_(open_ids[MAX_OPEN_STATES - 1 :]))
        )
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    db.add(
        OAuthState(
            owner_id=owner_id,
            session_id=session_id,
            state_hash=_hash(state),
            verifier=verifier,
            scope=scope,
            expires_at=at + STATE_TTL,
        )
    )
    db.flush()
    audit.append(
        db,
        owner_id=owner_id,
        actor=actor,
        action="google.connect.start",
        target=Ref("google_connection:gmail"),
        details={"scope": scope},
        now=at,
    )
    return auth_url(
        scope=scope,
        client_id=settings.google_client_id or "",
        redirect_uri=settings.google_redirect_uri or "",
        state=state,
        code_challenge=_challenge(verifier),
    )


@dataclass(frozen=True)
class Connected:
    """The result of a finished connect."""

    connection_id: uuid.UUID
    account_email: str
    reconnected: bool


def _spend_state(
    factory: sessionmaker[Session],
    *,
    state: str,
    owner_id: uuid.UUID,
    session_id: uuid.UUID,
    at: datetime,
) -> tuple[str, str]:
    """Delete the state (single use) and return its verifier and requested
    scope, or refuse."""
    if not _STATE.fullmatch(state):
        raise ConnectError("invalid_state")
    with factory() as db, db.begin():
        row = db.scalar(
            select(OAuthState)
            .where(OAuthState.state_hash == _hash(state))
            .with_for_update()
        )
        if row is None or row.owner_id != owner_id:
            raise ConnectError("invalid_state")
        verifier = row.verifier
        wanted = row.scope or GMAIL_READONLY
        good = row.session_id == session_id and row.expires_at > at
        db.delete(row)  # spent, whether or not it was good
    if not good:
        raise ConnectError("invalid_state")
    return verifier, wanted


def _connection_this_grant_ends(
    factory: sessionmaker[Session],
    client: GoogleClient,
    owner_id: uuid.UUID,
    access_token: str,
) -> uuid.UUID | None:
    """The owner's stored connection, if revoking this new grant also ends it:
    it does unless the new grant is for another account. When the account
    can't be read, assume the same one (fail closed: a reconnect, not a
    connection that looks fine but no longer works)."""
    with factory() as db:
        row = db.scalar(
            select(GoogleConnection).where(GoogleConnection.owner_id == owner_id)
        )
        if row is None or row.status != "active":
            return None
        stored = (row.id, row.account_email)
    try:
        email, _ = client.profile(access_token)
    except GoogleError:
        return stored[0]
    return stored[0] if email.lower() == stored[1].lower() else None


def finish(
    factory: sessionmaker[Session],
    settings: Settings,
    client: GoogleClient,
    *,
    owner_id: uuid.UUID,
    session_id: uuid.UUID,
    actor: str,
    code: str,
    state: str,
    now: datetime | None = None,
) -> Connected:
    """Check the state, exchange the code, check the grant, store it."""
    at = now or datetime.now(UTC)
    if not settings.google_configured():
        raise ConnectError("google_not_configured")
    verifier, wanted = _spend_state(
        factory, state=state, owner_id=owner_id, session_id=session_id, at=at
    )
    if not _CODE.fullmatch(code):
        raise ConnectError("invalid_code")
    try:
        tokens = client.exchange(
            code=code,
            verifier=verifier,
            client_id=settings.google_client_id or "",
            client_secret=_client_secret(settings),
            redirect_uri=settings.google_redirect_uri or "",
        )
    except GoogleAuthError:
        raise ConnectError("code_refused") from None
    except GoogleError:
        raise ConnectError("google_unavailable") from None
    if not scope_ok(tokens.scope, wanted) or tokens.refresh_token is None:
        # More (or other) than gmail.readonly, or no offline access: refuse
        # and give the grant back so nothing holds it.
        try:
            ended = _connection_this_grant_ends(
                factory, client, owner_id, tokens.access_token
            )
        except Exception:  # the revoke below must run whatever happens here
            logger.exception("could not check the stored Google connection")
            ended = None
        client.revoke(tokens.refresh_token or tokens.access_token)
        with factory() as db, db.begin():
            audit.append(
                db,
                owner_id=owner_id,
                actor=actor,
                action="google.connect.refused",
                target=Ref("google_connection:gmail"),
                details={
                    "reason": "scope"
                    if not scope_ok(tokens.scope, wanted)
                    else "offline"
                },
                now=at,
            )
        if ended is not None:
            # Google ends the whole grant for the account, the stored one too
            # (#179): stop using it now and say so, not at the next refresh.
            mark_needs_reconnect(
                factory, owner_id, ended, reason="scope_refused", notify=None, now=at
            )
            raise ConnectError("scope_refused_reconnect")
        raise ConnectError("scope_refused")
    try:
        email, history_id = client.profile(tokens.access_token)
    except GoogleError:
        client.revoke(tokens.refresh_token)
        raise ConnectError("google_unavailable") from None
    try:
        with factory() as db, db.begin():
            row = db.scalar(
                select(GoogleConnection)
                .where(GoogleConnection.owner_id == owner_id)
                .with_for_update()
            )
            reconnected = row is not None
            if row is not None and row.account_email.lower() != email.lower():
                refused = True
            else:
                refused = False
                if row is None:
                    row = GoogleConnection(
                        owner_id=owner_id,
                        account_email=email,
                        refresh_token=tokens.refresh_token,
                        scope=wanted,
                        history_id=history_id,
                    )
                    db.add(row)
                else:
                    row.refresh_token = tokens.refresh_token
                    row.status = "active"
                    row.scope = wanted
                    # Start over with a bounded first sync: a stale history id
                    # could skip mail that arrived while disconnected.
                    row.history_id = history_id
                    row.last_sync_at = None
                row.access_token = tokens.access_token
                row.access_expires_at = at + timedelta(
                    seconds=max(tokens.expires_in, 0)
                )
                db.flush()
                audit.append(
                    db,
                    owner_id=owner_id,
                    actor=actor,
                    action="google.connect",
                    target=Ref.of("google_connection", row.id),
                    details={"scope": wanted, "reconnected": reconnected},
                    now=at,
                )
                jobs.enqueue(
                    db,
                    owner_id=owner_id,
                    kind="gmail_sync",
                    key=f"connect-{uuid.uuid4()}",
                )
                connected = Connected(row.id, email, reconnected)
    except IntegrityError:
        # Two first connects raced and the other stored its grant first.
        # Google's revocation ends the whole grant for that user and client,
        # so revoking for the *same* account would cut off the winner too:
        # drop these tokens then; revoke only another account's grant.
        with factory() as db:
            winner = db.scalar(
                select(GoogleConnection).where(GoogleConnection.owner_id == owner_id)
            )
            same = winner is not None and winner.account_email.lower() == email.lower()
        if not same:
            client.revoke(tokens.refresh_token)
        raise ConnectError("connect_in_progress") from None
    if refused:
        client.revoke(tokens.refresh_token)
        raise ConnectError("other_account_connected")
    return connected
