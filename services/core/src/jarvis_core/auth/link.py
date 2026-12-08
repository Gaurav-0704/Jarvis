"""Link a new device with a one-time code (#45, ADR 0032).

1. **Start** (signed-in device A, step-up): a code valid for
   :data:`CODE_TTL` is shown once, as a QR code and as ``XXXX-XXXX-XXXX``.
   Starting a new link cancels the owner's other unfinished links.
2. **Redeem** (new device B, public, rate limited): the code is spent at
   once and yields a passkey registration challenge. A wrong secret counts
   against the code; after :data:`MAX_ATTEMPTS` the link is dead.
3. **Verify** (B, public, with a DPoP proof): the new passkey is checked and
   kept *pending* on the link with B's key thumbprint; a six-digit match
   string is made for both screens. Nothing is added yet.
4. **Confirm or reject** (a signed-in device, step-up): the owner sees B's
   name and the match string. Confirm adds the device (the same
   ``auth.device.add`` entry as any new passkey); reject ends the link.
5. **Claim** (B, public, with a proof from the same key as in step 3): once
   confirmed, B gets a session bound to that key, exactly once.

A stolen code alone is never enough: the owner confirms on a device they
already hold. B's device name is untrusted text shown on A: it follows the
assistant-name character rules and is sealed at rest. Every step is an
audit entry by code, ids only; code values never reach the database, a log
or the audit log.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Literal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from jarvis_core import audit
from jarvis_core.auth.service import (
    AuthError,
    IssuedSession,
    Principal,
    _add_device,
    _consume_challenge,
    _ensure_credential_free,
    _issue_session,
    _now,
    _registration_options,
    _store_challenge,
    _verify_registration,
    lock_link_starts,
    require_recent_auth,
)
from jarvis_core.db.models import Device, DeviceLink, User
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref

PURPOSE_LINK = "register.link"
CODE_TTL = timedelta(minutes=10)
CONFIRM_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5
# Wrong numbers typed on the signed-in device before the link closes.
MAX_CONFIRM_TRIES = 3
# Finished links are deleted this long after they expire (purge).
KEEP_ENDED = timedelta(days=1)
ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"  # no 0/O, 1/I/L, U
LOOKUP_LEN = 4  # about 20 bits: finds the link
SECRET_LEN = 8  # about 39 bits: checked, and only MAX_ATTEMPTS tries
CODE_LEN = LOOKUP_LEN + SECRET_LEN
_SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}
_SALT_LEN = 16
_DUMMY = b"\x00" * _SALT_LEN + b"\x00" * 32
UNFINISHED = ("open", "redeemed", "verified", "confirmed")
# What a new link cancels: links still waiting. A confirmed link already
# added its device, so it is never cancelled (only its claim can expire).
WAITING = ("open", "redeemed", "verified")

LinkState = Literal[
    "open",
    "redeemed",
    "verified",
    "confirmed",
    "claimed",
    "rejected",
    "cancelled",
    "failed",
    "expired",
]


@dataclass(frozen=True)
class StartedLink:
    """A new link: the code is returned once and never stored."""

    link_id: uuid.UUID
    code: str
    expires_at: datetime


@dataclass(frozen=True)
class LinkStatus:
    """What the signed-in device shows."""

    link_id: uuid.UUID
    status: LinkState
    device_name: str | None
    match: str | None
    expires_at: datetime


class MatchMismatchError(Exception):
    """The number typed on the signed-in device isn't the new device's."""

    def __init__(self, tries_left: int) -> None:
        super().__init__("match number mismatch")
        self.tries_left = tries_left


class CodeReusedError(Exception):
    """A code that was already redeemed was entered again: two devices hold
    it. The waiting link (if any) is closed; nothing must be confirmed."""


@dataclass(frozen=True)
class ClaimResult:
    """For the new device: signed in, still waiting, or ended."""

    # "added": the owner confirmed, so the device exists, but the claim window
    # passed: the new device signs in with its passkey instead.
    state: Literal["signed_in", "waiting", "ended", "added"]
    session: IssuedSession | None = None


def normalise(code: str) -> str | None:
    """Upper-case, drop spaces and dashes; ``None`` unless code-shaped."""
    raw = "".join(ch for ch in code.upper() if ch not in " -\t")
    if len(raw) != CODE_LEN or any(ch not in ALPHABET for ch in raw):
        return None
    return raw


def format_code(raw: str) -> str:
    """``ABCD-EFGH-JKMN``."""
    return "-".join(raw[i : i + 4] for i in range(0, len(raw), 4))


def _lookup_hash(raw: str) -> bytes:
    return hashlib.sha256(b"jarvis link v1:" + raw[:LOOKUP_LEN].encode()).digest()


def _secret_hash(secret: str, salt: bytes) -> bytes:
    return salt + hashlib.scrypt(secret.encode(), salt=salt, **_SCRYPT)


def _secret_matches(raw: str, stored: bytes) -> bool:
    salt = stored[:_SALT_LEN]
    return hmac.compare_digest(_secret_hash(raw[LOOKUP_LEN:], salt), stored)


def _new_match() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _audit(
    db: Session, link: DeviceLink, action: str, actor: str, **details: Any
) -> None:
    audit.append(
        db,
        owner_id=link.owner_id,
        actor=actor,
        action=action,
        target=Ref.of("device_link", link.id),
        details=details or None,
    )


def _state(link: DeviceLink, now: datetime) -> LinkState:
    if link.status in UNFINISHED and link.expires_at <= now:
        return "expired"
    return link.status  # type: ignore[return-value]


# --- device A ---------------------------------------------------------------


def start(db: Session, settings: Settings, principal: Principal) -> StartedLink:
    """Start a link (step-up). Cancels the owner's other unfinished links."""
    require_recent_auth(settings, principal)
    # One start at a time per owner, so two concurrent starts can't both
    # leave an open code: the second waits, then cancels the first.
    lock_link_starts(db, principal.user_id)
    # A revoke that committed after this request was authenticated ended the
    # device's links already; don't start a new one from it (#240 review).
    # Read from the database, not the session: authentication loaded this
    # device into it before the revoke committed (#495 review).
    starter = db.get(Device, principal.device_id, populate_existing=True)
    if starter is None or starter.revoked_at is not None:
        raise AuthError("the device that started the link is revoked")
    now = _now()
    for old in db.scalars(
        select(DeviceLink)
        .where(
            DeviceLink.owner_id == principal.user_id,
            DeviceLink.status.in_(WAITING),
        )
        .with_for_update()
    ):
        old.status = "cancelled"
        _audit(db, old, "auth.link.cancel", principal.actor, reason="replaced")
    raw = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))
    link = DeviceLink(
        owner_id=principal.user_id,
        created_by_device_id=principal.device_id,
        lookup_hash=_lookup_hash(raw),
        code_hash=_secret_hash(raw[LOOKUP_LEN:], secrets.token_bytes(_SALT_LEN)),
        status="open",
        attempts=0,
        expires_at=now + CODE_TTL,
    )
    db.add(link)
    db.flush()
    _audit(
        db,
        link,
        "auth.link.issue",
        principal.actor,
        from_device=Ref.of("device", principal.device_id),
    )
    return StartedLink(
        link_id=link.id, code=format_code(raw), expires_at=link.expires_at
    )


def cancel_started_by(
    db: Session, owner_id: uuid.UUID, device_id: uuid.UUID, actor: str
) -> int:
    """End the links ``device_id`` started that still wait (#240): called when
    that device is revoked, in the same transaction. A confirmed link already
    added its device and is left alone (its claim ends on its own if that
    device is revoked). The caller holds :func:`lock_link_starts`, so no new
    link from this device can appear meanwhile. Every row is locked before
    the first audit entry takes the owner's audit lock: link routes lock in
    that order too (#495 review). Returns how many links ended."""
    rows = db.scalars(
        select(DeviceLink)
        .where(
            DeviceLink.owner_id == owner_id,
            DeviceLink.created_by_device_id == device_id,
            DeviceLink.status.in_(WAITING),
        )
        .order_by(DeviceLink.id)
        .with_for_update()
    ).all()
    for waiting in rows:
        waiting.status = "cancelled"
        _audit(
            db,
            waiting,
            "auth.link.cancel",
            actor,
            reason="device_revoked",
            device=Ref.of("device", device_id),
        )
    return len(rows)


def _owned(db: Session, principal: Principal, link_id: uuid.UUID) -> DeviceLink:
    link = db.get(DeviceLink, link_id, with_for_update=True)
    if link is None or link.owner_id != principal.user_id:
        raise LookupError(link_id)  # the route answers 404, no oracle
    return link


def status(db: Session, principal: Principal, link_id: uuid.UUID) -> LinkStatus:
    """The link as the owner's signed-in device sees it."""
    link = db.get(DeviceLink, link_id)
    if link is None or link.owner_id != principal.user_id:
        raise LookupError(link_id)
    state = _state(link, _now())
    return LinkStatus(
        link_id=link.id,
        status=state,
        device_name=link.device_name if state in ("redeemed", "verified") else None,
        # Never sent to the signed-in device: the owner types the number the
        # new device shows, so a device that never got one can't be confirmed.
        match=None,
        expires_at=link.expires_at,
    )


def confirm(
    db: Session,
    settings: Settings,
    principal: Principal,
    link_id: uuid.UUID,
    *,
    typed_match: str,
) -> Device:
    """Add the new device (step-up), only if the owner typed the number the
    new device shows. A wrong number counts; after :data:`MAX_CONFIRM_TRIES`
    the link closes. Raises :class:`MatchMismatchError` (the caller commits)."""
    require_recent_auth(settings, principal)
    link = _owned(db, principal, link_id)
    if _state(link, _now()) != "verified":
        raise AuthError("link is not waiting for confirmation")
    # ASCII digits only: str.isdigit() also accepts "²" and other digits that
    # compare_digest refuses (a 500 instead of a wrong-number answer).
    typed = "".join(ch for ch in typed_match if ch in "0123456789")
    if not link.match_code or not hmac.compare_digest(typed, link.match_code):
        link.attempts += 1
        left = MAX_CONFIRM_TRIES - link.attempts
        if left <= 0:
            link.status = "failed"
        _audit(
            db,
            link,
            "auth.link.mismatch",
            principal.actor,
            tries=link.attempts,
            ended=left <= 0,
        )
        raise MatchMismatchError(max(left, 0))
    if link.credential_id is None or link.public_key is None or not link.device_name:
        raise AuthError("link has no pending passkey")  # pragma: no cover
    verified = SimpleNamespace(
        credential_id=link.credential_id,
        credential_public_key=link.public_key,
        sign_count=link.sign_count or 0,
    )
    device = _add_device(db, link.owner_id, link.device_name, verified)
    link.status = "confirmed"
    link.new_device_id = device.id
    link.expires_at = _now() + CONFIRM_TTL  # time for the new device to claim
    audit.append(
        db,
        owner_id=link.owner_id,
        actor=principal.actor,
        action="auth.device.add",
        target=Ref.of("device", device.id),
        details={
            "from_device": Ref.of("device", principal.device_id),
            "via": Ref.of("device_link", link.id),
        },
    )
    _audit(db, link, "auth.link.confirm", principal.actor)
    return device


def reject(db: Session, principal: Principal, link_id: uuid.UUID) -> None:
    """End an unfinished link (no step-up: refusing is always allowed)."""
    link = _owned(db, principal, link_id)
    if link.status not in ("open", "redeemed", "verified"):
        return
    link.status = "rejected"
    _audit(db, link, "auth.link.reject", principal.actor)


# --- device B (public) ----------------------------------------------------------


def _refuse_reuse(db: Session, raw: str, now: datetime) -> None:
    """A correct code for a link that was already redeemed means a second
    device holds the code (someone else may have redeemed it first). Close a
    link still waiting for the owner, so nothing can be confirmed by mistake,
    and tell this device plainly. Only the holder of the full code (about 59
    bits) learns it was used. Raises :class:`CodeReusedError`."""
    used = list(
        db.scalars(
            select(DeviceLink)
            .where(
                DeviceLink.lookup_hash == _lookup_hash(raw),
                DeviceLink.status.in_(("redeemed", "verified", "confirmed", "claimed")),
                DeviceLink.created_at > now - (CODE_TTL + 2 * CONFIRM_TTL),
            )
            .with_for_update()
        )
    )
    reused = next((c for c in used if _secret_matches(raw, c.code_hash)), None)
    if reused is None:
        return
    closed = reused.status in ("redeemed", "verified")
    if closed:
        reused.status = "failed"
    _audit(db, reused, "auth.link.reuse", "system", ended=closed)
    raise CodeReusedError


def redeem_options(
    db: Session, settings: Settings, *, code: str, device_name: str
) -> tuple[uuid.UUID, str]:
    """Spend a link code; return a passkey registration challenge.

    One uniform :class:`AuthError` for a malformed, unknown, used, expired or
    wrong code. A wrong secret counts against the link it names.
    """
    raw = normalise(code)
    if raw is None:
        _secret_matches("A" * CODE_LEN, _DUMMY)
        raise AuthError("link code malformed")
    now = _now()
    candidates = list(
        db.scalars(
            select(DeviceLink)
            .where(
                DeviceLink.lookup_hash == _lookup_hash(raw),
                DeviceLink.status == "open",
                DeviceLink.expires_at > now,
            )
            .with_for_update()
        )
    )
    if not candidates:
        _secret_matches(raw, _DUMMY)
    match = next((c for c in candidates if _secret_matches(raw, c.code_hash)), None)
    if match is None:
        _refuse_reuse(db, raw, now)
        for link in candidates:
            link.attempts += 1
            if link.attempts >= MAX_ATTEMPTS:
                link.status = "failed"
            _audit(
                db,
                link,
                "auth.link.failed",
                "system",
                attempts=link.attempts,
                ended=link.status == "failed",
            )
        raise AuthError("link code invalid")
    # The row is locked (FOR UPDATE above), so two redeems of one code are
    # serialised: the second finds it no longer open and gets the refusal.
    match.status = "redeemed"
    match.device_name = device_name  # sealed by the ORM
    db.flush()
    user = db.get(User, match.owner_id)
    if user is None:  # pragma: no cover - FK cascade
        raise AuthError("unknown user")
    # No AuthError past this point: the spent code must be committed.
    existing = list(
        db.scalars(
            select(Device.credential_id).where(
                Device.owner_id == user.id, Device.revoked_at.is_(None)
            )
        )
    )
    challenge, options = _registration_options(
        settings, user_id=user.id, user_name=user.display_name, exclude=existing
    )
    cid = _store_challenge(
        db,
        settings,
        purpose=PURPOSE_LINK,
        challenge=challenge,
        owner_id=user.id,
        data={"link_id": str(match.id)},
    )
    _audit(db, match, "auth.link.redeem", "system")
    return cid, options


def verify(
    db: Session,
    settings: Settings,
    *,
    challenge_id: uuid.UUID,
    credential: dict[str, Any],
    jkt: str,
) -> tuple[uuid.UUID, str]:
    """Check the new passkey and keep it pending; return the link id and the
    match string. The new device's key ``jkt`` is the only one that can claim."""
    if not jkt:
        raise AuthError("a proof of the new device's key is required")
    row = _consume_challenge(db, challenge_id, PURPOSE_LINK)
    link = db.get(DeviceLink, uuid.UUID(row.data["link_id"]), with_for_update=True)
    if link is None or link.owner_id != row.owner_id:
        raise AuthError("link vanished")
    if _state(link, _now()) != "redeemed":
        raise AuthError("link is not waiting for a passkey")
    try:
        checked = _verify_registration(settings, credential, row.challenge)
        _ensure_credential_free(db, checked.credential_id)
    except AuthError:
        # The code is spent and its challenge used: end the link now rather
        # than leave it stuck until it expires (the route commits this).
        link.status = "failed"
        _audit(db, link, "auth.link.failed", "system", reason="passkey")
        raise
    link.credential_id = checked.credential_id
    link.public_key = checked.credential_public_key
    link.sign_count = checked.sign_count
    link.jkt = jkt
    link.match_code = _new_match()
    link.status = "verified"
    link.attempts = 0  # from here it counts wrong numbers typed at confirm
    link.expires_at = _now() + CONFIRM_TTL
    _audit(db, link, "auth.link.verify", "system")
    return link.id, link.match_code


def claim(
    db: Session,
    settings: Settings,
    *,
    link_id: uuid.UUID,
    jkt: str,
    kept: bool = False,
) -> ClaimResult:
    """For the new device, proving the key it registered with: a session once
    the owner confirmed (once only), else waiting or ended."""
    link = db.get(DeviceLink, link_id, with_for_update=True)
    if (
        link is None
        or not link.jkt
        or not jkt
        or not hmac.compare_digest(link.jkt, jkt)
    ):
        raise AuthError("unknown link or another key")
    state = _state(link, _now())
    if state == "verified":
        return ClaimResult("waiting")
    device = db.get(Device, link.new_device_id) if link.new_device_id else None
    if device is not None and device.revoked_at is not None:
        if link.status == "confirmed":
            link.status = "cancelled"
            _audit(db, link, "auth.link.cancel", "system", reason="device_revoked")
        return ClaimResult("ended")
    if state != "confirmed" or device is None:
        # Confirmed earlier but the claim window passed: the device exists.
        added = device is not None and link.status in ("confirmed", "claimed")
        return ClaimResult("added" if added and link.status != "claimed" else "ended")
    session = _issue_session(db, settings, device, jkt=jkt, fresh=False, kept=kept)
    link.status = "claimed"
    _audit(db, link, "auth.link.claim", f"user:{link.owner_id}", kept=kept)
    return ClaimResult("signed_in", session)


def purge_ended(factory: Any, now: datetime | None = None) -> int:
    """Delete links a day after they expired, whatever their state (the sweep).

    By then every link is over: claimed, refused, cancelled, failed or
    expired. The rows hold the sealed device name, a pending passkey's
    public key and credential id, and a key thumbprint, none of which is
    needed afterwards. The audit log keeps the ids. Returns how many."""
    at = now or _now()
    with factory() as db, db.begin():
        result = db.execute(
            delete(DeviceLink).where(DeviceLink.expires_at < at - KEEP_ENDED)
        )
    return int(getattr(result, "rowcount", 0) or 0)
