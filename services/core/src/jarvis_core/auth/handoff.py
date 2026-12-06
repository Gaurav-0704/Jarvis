"""Native passkey ceremonies through the system browser sheet (ADR 0023, #263).

**Protected path** (auth and approvals, rule 11).

A native app can't use the owner's passkeys directly on a tailnet-only host
(no association file can be fetched, ADR 0023). So the ceremony runs in the
system browser sheet (ASWebAuthenticationSession, Chrome Custom Tabs / Auth
Tab) on the server's own origin, and its result is handed back to the app,
bound to the app's device key. As in OAuth for native apps (RFC 8252, with
PKCE):

* the app keeps a random **verifier** and sends only its SHA-256;
* the page gets a one-time **result code** and passes it back in the
  redirect to the app (``jarvis://handoff?code=…&state=…``);
* the app **claims** with the result code, the verifier and a DPoP proof from
  the same key. Another app that catches the redirect has neither the
  verifier nor the key; a page holding only the ceremony URL has no code.

Three kinds, and no stand-alone sign-in (a sign-in started with an
attacker's key and finished by the owner's passkey would give the attacker a
session):

* ``link``: the ADR 0032 link flow. The page redeems the code as today
  (``/auth/link/options``), then verifies through :func:`link_verify`, which
  binds the pending link to the **app's** key. The row is created here, once
  the owner is known. The page never sees the link id: only the claim
  returns it, and the owner still confirms on a signed-in device by typing
  the match number the app shows.
* ``step_up`` and ``approve``: started by the app's **session** (and a proof
  from its bound key). The page proves the owner's passkey through
  hand-off-scoped routes that call the existing step-up and approval code
  with the app's session as the principal, so the session is stepped up and
  the approval signed exactly as on the web (ADR 0022 unchanged).

Hand-off tokens, result codes and verifiers are stored only as SHA-256
hashes; every row is single use and lives :data:`TTL`. Every step is an audit
entry written by code, ids and codes only.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from jarvis_core import audit
from jarvis_core.auth import link as links
from jarvis_core.auth.service import AuthError, Principal, _now
from jarvis_core.db.models import AuthSession, Device, DeviceLink, NativeHandoff
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref

TTL = timedelta(minutes=5)
Kind = Literal["link", "step_up", "approve"]
SESSION_KINDS: tuple[str, ...] = ("step_up", "approve")
# base64url SHA-256 (43 chars) and RFC 7638 thumbprints (43 chars).
_B64_256 = re.compile(r"^[A-Za-z0-9_-]{43}$")


class HandoffError(Exception):
    """A refused hand-off step. ``code`` is a fixed reason for the audit log
    and the client; never echoes input."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Started:
    token: str  # shown once, in the ceremony URL's fragment; never stored
    expires_at: datetime


@dataclass(frozen=True)
class Claimed:
    owner_id: uuid.UUID
    kind: str
    link_id: uuid.UUID | None = None
    match: str | None = None
    approval_id: uuid.UUID | None = None


def _hash(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def _b64_hash(value: str) -> str:
    raw = hashlib.sha256(value.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _check_b64_256(value: str, what: str) -> str:
    if not _B64_256.fullmatch(value or ""):
        raise HandoffError(f"bad_{what}")
    return value


def _audit(
    db: Session, row: NativeHandoff, action: str, actor: str, **details: Any
) -> None:
    audit.append(
        db,
        owner_id=row.owner_id,
        actor=actor,
        action=action,
        target=Ref.of("handoff", row.id),
        details={"kind": row.kind, **details},
    )


def _new_result(row: NativeHandoff) -> str:
    code = secrets.token_urlsafe(32)
    row.result_hash = _hash(code)
    row.status = "done"
    return code


# --- step-up and approve: started by the app's session ----------------------


def start(
    db: Session,
    principal: Principal,
    *,
    kind: str,
    verifier_hash: str,
    approval_id: uuid.UUID | None = None,
) -> Started:
    """The signed-in app starts a step-up or an approval in the browser sheet.
    The app's session and bound key are recorded; the page acts for them."""
    if kind not in SESSION_KINDS:
        raise HandoffError("bad_kind")
    if (kind == "approve") != (approval_id is not None):
        raise HandoffError("bad_kind")
    if not principal.jkt:
        raise HandoffError("no_key")
    _check_b64_256(verifier_hash, "verifier")
    token = secrets.token_urlsafe(32)
    row = NativeHandoff(
        owner_id=principal.user_id,
        kind=kind,
        jkt=principal.jkt,
        session_id=principal.session_id,
        approval_id=approval_id,
        token_hash=_hash(token),
        verifier_hash=verifier_hash,
        status="open",
        expires_at=_now() + TTL,
    )
    db.add(row)
    db.flush()
    _audit(db, row, "auth.handoff.start", principal.actor)
    return Started(token=token, expires_at=row.expires_at)


def _open_by_token(db: Session, token: str) -> NativeHandoff:
    """The open, unexpired hand-off a ceremony URL's token names. One uniform
    refusal for unknown, used and expired tokens."""
    if not token or len(token) > 128:
        raise HandoffError("unknown")
    row = db.scalar(
        select(NativeHandoff)
        .where(NativeHandoff.token_hash == _hash(token))
        .with_for_update()
    )
    if row is None or row.status != "open" or row.expires_at <= _now():
        raise HandoffError("unknown")
    return row


def principal_for(db: Session, row: NativeHandoff, *, idle_hours: int) -> Principal:
    """The app's session the hand-off acts for, if it is still valid (the same
    checks as :func:`service.authenticate`) and still bound to the same key.
    The browser page never gets its own session."""
    session = db.get(AuthSession, row.session_id) if row.session_id else None
    now = _now()
    if (
        session is None
        or session.owner_id != row.owner_id
        or session.revoked_at is not None
        or session.expires_at <= now
        or session.last_seen_at + timedelta(hours=idle_hours) <= now
        or not session.jkt
        or not hmac.compare_digest(session.jkt, row.jkt)
    ):
        raise HandoffError("session_ended")
    device = db.get(Device, session.device_id)
    if (
        device is None
        or device.revoked_at is not None
        or device.owner_id != session.owner_id
    ):
        raise HandoffError("session_ended")
    return Principal(
        user_id=session.owner_id,
        device_id=device.id,
        session_id=session.id,
        authenticated_at=session.authenticated_at,
        jkt=session.jkt,
    )


def for_ceremony(
    db: Session, token: str, *, idle_hours: int
) -> tuple[NativeHandoff, Principal]:
    """The hand-off and the app's principal, for the page's options and
    verify calls (step-up and approve only)."""
    row = _open_by_token(db, token)
    if row.kind not in SESSION_KINDS:
        raise HandoffError("unknown")
    return row, principal_for(db, row, idle_hours=idle_hours)


def finish(db: Session, row: NativeHandoff) -> str:
    """The ceremony passed: mark the hand-off done and return the one-time
    result code for the redirect to the app."""
    code = _new_result(row)
    _audit(db, row, "auth.handoff.done", "system")
    return code


def fail(db: Session, row: NativeHandoff, reason: str) -> None:
    """The ceremony was refused: the hand-off ends (single use)."""
    row.status = "failed"
    _audit(db, row, "auth.handoff.failed", "system", reason=reason)


# --- link: the row is made at verify, once the owner is known ---------------


def link_verify(
    db: Session,
    settings: Settings,
    *,
    challenge_id: uuid.UUID,
    credential: dict[str, Any],
    jkt: str,
    verifier_hash: str,
) -> str:
    """The page finishes the link's passkey step for the native app: the
    pending link is bound to the **app's** key ``jkt`` (not the browser's).
    Returns the result code only; the link id and match number are given to
    the app at :func:`claim`."""
    _check_b64_256(jkt, "key")
    _check_b64_256(verifier_hash, "verifier")
    link_id, _match = links.verify(
        db, settings, challenge_id=challenge_id, credential=credential, jkt=jkt
    )
    link_row = db.get(DeviceLink, link_id)
    if link_row is None:  # pragma: no cover - just verified
        raise AuthError("link vanished")
    row = NativeHandoff(
        owner_id=link_row.owner_id,
        kind="link",
        jkt=jkt,
        link_id=link_id,
        verifier_hash=verifier_hash,
        status="open",
        expires_at=_now() + TTL,
    )
    db.add(row)
    db.flush()
    code = _new_result(row)
    _audit(db, row, "auth.handoff.done", "system")
    return code


# --- claim: the app, with the result code, the verifier and its key ---------


def claim(db: Session, *, result_code: str, verifier: str, jkt: str) -> Claimed:
    """The app proves it started this hand-off: the result code from the
    redirect, the verifier whose hash it sent, and a proof from the same key.
    Single use. One uniform refusal, so a probe learns nothing."""
    if not result_code or len(result_code) > 128 or not verifier or len(verifier) > 128:
        raise HandoffError("unknown")
    row = db.scalar(
        select(NativeHandoff)
        .where(NativeHandoff.result_hash == _hash(result_code))
        .with_for_update()
    )
    if row is None or row.status != "done" or row.expires_at <= _now():
        raise HandoffError("unknown")
    ok_verifier = hmac.compare_digest(_b64_hash(verifier), row.verifier_hash)
    ok_key = bool(jkt) and hmac.compare_digest(row.jkt, jkt)
    if not (ok_verifier and ok_key):
        # The real app always has both: a wrong one means the code was
        # caught by someone else. End the hand-off (the caller commits).
        row.status = "failed"
        _audit(
            db,
            row,
            "auth.handoff.refused",
            "system",
            reason="verifier" if not ok_verifier else "key",
        )
        raise HandoffError("unknown")
    row.status = "claimed"
    _audit(db, row, "auth.handoff.claim", "system")
    match = None
    if row.link_id is not None:
        link_row = db.get(DeviceLink, row.link_id)
        match = link_row.match_code if link_row is not None else None
    return Claimed(
        owner_id=row.owner_id,
        kind=row.kind,
        link_id=row.link_id,
        match=match,
        approval_id=row.approval_id,
    )


def end_claimed(db: Session, *, result_code: str, reason: str) -> None:
    """A claim that passed the checks was refused afterwards (a replayed
    DPoP proof): end the hand-off, so the rolled-back claim can't leave it
    open for another try (the caller commits)."""
    row = db.scalar(
        select(NativeHandoff)
        .where(NativeHandoff.result_hash == _hash(result_code))
        .with_for_update()
    )
    if row is None or row.status != "done":
        return
    row.status = "failed"
    _audit(db, row, "auth.handoff.refused", "system", reason=reason)


def purge_ended(factory: Any, now: datetime | None = None) -> int:
    """Delete hand-offs a day after they expired (the periodic sweep)."""
    from sqlalchemy import delete

    at = now or _now()
    with factory() as db, db.begin():
        result = db.execute(
            delete(NativeHandoff).where(
                NativeHandoff.expires_at < at - timedelta(days=1)
            )
        )
    return int(getattr(result, "rowcount", 0) or 0)
