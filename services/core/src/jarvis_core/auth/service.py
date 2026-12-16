"""Passkey registration and login, sessions, and device management.

Flows:

* **Bootstrap** (first owner): ``register_options`` with the bootstrap token,
  then ``register_verify``. Creates the user, their settings row, the first
  device, and a session. Closed once any user exists.
* **Add device** (authenticated): same ceremony, for the signed-in owner.
* **Login**: ``login_options`` issues a challenge for a discoverable
  credential (no user hint); ``login_verify`` checks the assertion against a
  non-revoked device and creates a session bound to that device.

Challenges are single-use: consumed with an atomic UPDATE ... WHERE used_at
IS NULL AND not expired. Every security event is written to the audit log by
this code.

Every session is bound to the client key whose thumbprint (``jkt``) came with
the request that created it (#17, ADR 0016); ``auth.deps`` checks a proof by
that key on every request. A session also ends after ``session_idle_hours``
without a request.

Transaction contract: routes **commit** before answering 401 on
:class:`AuthError`, so a consumed challenge stays consumed and failure audit
entries persist. Every function therefore raises ``AuthError`` only before
it creates any account, device or session state.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.orm import Session
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import parse_authentication_credential_json
from webauthn.helpers.exceptions import (
    InvalidAuthenticationResponse,
    InvalidCBORData,
    InvalidJSONStructure,
    InvalidRegistrationResponse,
)
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from jarvis_core import audit
from jarvis_core.audit import ref
from jarvis_core.auth.tokens import hash_token, new_session_token, tokens_equal
from jarvis_core.db.models import (
    AuthChallenge,
    AuthSession,
    Device,
    MemorySettings,
    PushSubscription,
    User,
    UserSettings,
)
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref

PURPOSE_BOOTSTRAP = "register.bootstrap"
PURPOSE_ADD_DEVICE = "register.device"
PURPOSE_LOGIN = "login"
PURPOSE_STEP_UP = "step_up"
_BOOTSTRAP_LOCK = 0x4A42  # advisory lock key for first-owner registration
_WEBAUTHN_ERRORS = (
    InvalidRegistrationResponse,
    InvalidAuthenticationResponse,
    InvalidJSONStructure,
    InvalidCBORData,
    ValueError,
    KeyError,
    TypeError,
)


class AuthError(Exception):
    """Authentication failed. The message is never shown to the client."""


class StepUpRequiredError(Exception):
    """A sensitive action needs a fresh passkey assertion (403)."""


class LastDeviceError(Exception):
    """Refused: revoking the owner's last active device would lock them out."""


@dataclass(frozen=True)
class Principal:
    """The authenticated caller.

    ``authenticated_at`` is when this session last proved possession of a
    passkey (login, bootstrap, or step-up). Sensitive actions require it to
    be recent (:func:`require_recent_auth`).
    """

    user_id: uuid.UUID
    device_id: uuid.UUID
    session_id: uuid.UUID
    authenticated_at: datetime
    # The client key this session is bound to (#17).
    jkt: str | None = None
    # "Keep me signed in on this device" (ADR 0041).
    kept: bool = False

    @property
    def actor(self) -> str:
        """Actor string for the audit log and policy gate."""
        return f"user:{self.user_id}"


@dataclass(frozen=True)
class IssuedSession:
    """A new session. ``token`` is shown to the client once, never stored."""

    token: str
    expires_at: datetime
    user_id: uuid.UUID
    device_id: uuid.UUID
    kept: bool = False


def _now() -> datetime:
    return datetime.now(UTC)


def _purge_expired_challenges(db: Session, now: datetime) -> None:
    db.execute(delete(AuthChallenge).where(AuthChallenge.expires_at < now))


def _store_challenge(
    db: Session,
    settings: Settings,
    *,
    purpose: str,
    challenge: bytes,
    owner_id: uuid.UUID | None,
    data: dict[str, Any],
) -> uuid.UUID:
    now = _now()
    _purge_expired_challenges(db, now)
    if owner_id is None:
        # Unauthenticated (login) challenges are bounded: at the cap, the
        # oldest unused ones are evicted instead of refusing new ones, so a
        # flood can't grow the table or lock the owner out with 429s. (A very
        # fast flood can still evict a pending challenge; per-IP rate limiting
        # is issue #15, required before Phase 3.)
        keep = settings.max_open_login_challenges - 1
        newest_kept = (
            select(AuthChallenge.id)
            .where(AuthChallenge.owner_id.is_(None), AuthChallenge.used_at.is_(None))
            .order_by(AuthChallenge.created_at.desc(), AuthChallenge.id.desc())
            .limit(keep)
        )
        db.execute(
            delete(AuthChallenge).where(
                AuthChallenge.owner_id.is_(None),
                AuthChallenge.used_at.is_(None),
                AuthChallenge.id.not_in(newest_kept),
            )
        )
    row = AuthChallenge(
        owner_id=owner_id,
        purpose=purpose,
        challenge=challenge,
        data=data,
        expires_at=now + timedelta(seconds=settings.challenge_ttl_seconds),
    )
    db.add(row)
    db.flush()
    return row.id


def _consume_challenge(
    db: Session, challenge_id: uuid.UUID, purpose: str
) -> AuthChallenge:
    """Mark a challenge used, atomically. Raises if missing, used or expired."""
    now = _now()
    consumed = db.execute(
        update(AuthChallenge)
        .where(
            AuthChallenge.id == challenge_id,
            AuthChallenge.purpose == purpose,
            AuthChallenge.used_at.is_(None),
            AuthChallenge.expires_at > now,
        )
        .values(used_at=now)
        .returning(AuthChallenge.id)
    ).scalar_one_or_none()
    if consumed is None:
        raise AuthError("challenge invalid, used, or expired")
    row = db.get(AuthChallenge, challenge_id)
    if row is None:  # pragma: no cover - just updated
        raise AuthError("challenge vanished")
    return row


# A kept session ends this long after sign-in, never later (ADR 0041).
KEPT_SESSION_HOURS = 168


def _issue_session(
    db: Session,
    settings: Settings,
    device: Device,
    *,
    jkt: str,
    fresh: bool = True,
    kept: bool = False,
) -> IssuedSession:
    """A new session for ``device``, bound to client key ``jkt`` (#17).

    ``fresh=False`` (a linked device claiming its session, #45): the session
    starts outside the step-up window, so sensitive actions ask for a
    passkey check first; claiming proves only the key, not the passkey."""
    if not jkt:
        raise ValueError("a session must be bound to a client key")
    token = new_session_token()
    now = _now()
    hours = settings.session_ttl_hours
    if kept:
        # Kept sessions are 7 days absolute (ADR 0041), whatever the TTL.
        hours = min(hours, KEPT_SESSION_HOURS)
    expires = now + timedelta(hours=hours)
    db.add(
        AuthSession(
            owner_id=device.owner_id,
            device_id=device.id,
            authenticated_at=(
                now
                if fresh
                else now - timedelta(seconds=settings.step_up_window_seconds + 1)
            ),
            token_hash=hash_token(token),
            expires_at=expires,
            jkt=jkt,
            last_seen_at=now,
            kept=kept,
        )
    )
    db.flush()
    return IssuedSession(
        token=token,
        expires_at=expires,
        user_id=device.owner_id,
        device_id=device.id,
        kept=kept,
    )


def any_user_exists(db: Session) -> bool:
    """Whether any account exists (bootstrap is closed if so)."""
    return bool(db.scalar(select(exists().where(User.id.is_not(None)))))


def _registration_options(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    user_name: str,
    exclude: list[bytes],
) -> tuple[bytes, str]:
    options = generate_registration_options(
        rp_id=settings.rp_id,
        rp_name=settings.rp_name,
        user_id=user_id.bytes,
        user_name=user_name,
        user_display_name=user_name,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=c) for c in exclude],
    )
    return options.challenge, options_to_json(options)


# --- bootstrap: first owner -------------------------------------------------


def check_bootstrap(db: Session, settings: Settings, given: str | None) -> None:
    """Allow bootstrap only with the right token and while no user exists."""
    expected = settings.bootstrap_token
    if (
        expected is None
        or not given
        or not tokens_equal(given, expected.get_secret_value())
    ):
        raise AuthError("bootstrap not permitted")
    if any_user_exists(db):
        raise AuthError("bootstrap closed: an owner already exists")


def bootstrap_options(
    db: Session, settings: Settings, *, display_name: str, device_name: str
) -> tuple[uuid.UUID, str]:
    """Start registering the first owner. Returns (challenge_id, options JSON)."""
    user_id = uuid.uuid4()
    challenge, options = _registration_options(
        settings, user_id=user_id, user_name=display_name, exclude=[]
    )
    cid = _store_challenge(
        db,
        settings,
        purpose=PURPOSE_BOOTSTRAP,
        challenge=challenge,
        owner_id=user_id,
        data={"display_name": display_name, "device_name": device_name},
    )
    return cid, options


def bootstrap_verify(
    db: Session,
    settings: Settings,
    *,
    challenge_id: uuid.UUID,
    credential: dict[str, Any],
    jkt: str,
    kept: bool = False,
) -> IssuedSession:
    """Finish registering the first owner and sign them in."""
    row = _consume_challenge(db, challenge_id, PURPOSE_BOOTSTRAP)
    if row.owner_id is None:  # pragma: no cover - always set for bootstrap
        raise AuthError("bootstrap challenge has no owner")
    # Serialise bootstraps, then re-check: two racing requests can't both win.
    db.execute(select(func.pg_advisory_xact_lock(_BOOTSTRAP_LOCK)))
    if any_user_exists(db):
        raise AuthError("bootstrap closed: an owner already exists")
    verified = _verify_registration(settings, credential, row.challenge)
    _ensure_credential_free(db, verified.credential_id)
    # No AuthError can be raised past this point (routes commit on AuthError,
    # so nothing partial may exist when one is raised).
    user_id = row.owner_id
    db.add(User(id=user_id, owner_id=user_id, display_name=row.data["display_name"]))
    db.flush()
    db.add(UserSettings(owner_id=user_id))
    # Owner decision D14 (Phase 13): memory is on for the install's owner
    # from the start. Every other account keeps the code default (off).
    db.add(MemorySettings(owner_id=user_id, enabled=True, enabled_at=datetime.now(UTC)))
    device = _add_device(db, user_id, row.data["device_name"], verified)
    session = _issue_session(db, settings, device, jkt=jkt, kept=kept)
    audit.append(
        db,
        owner_id=user_id,
        actor=f"user:{user_id}",
        action="auth.owner.bootstrap",
        target=Ref.of("device", device.id),
        details={"kept": kept, "memory": True},
    )
    return session


# --- add another device (authenticated) --------------------------------------


def add_device_options(
    db: Session, settings: Settings, principal: Principal, *, device_name: str
) -> tuple[uuid.UUID, str]:
    """Start registering another passkey for the signed-in owner (step-up)."""
    require_recent_auth(settings, principal)
    user = db.get(User, principal.user_id)
    if user is None:
        raise AuthError("unknown user")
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
        purpose=PURPOSE_ADD_DEVICE,
        challenge=challenge,
        owner_id=user.id,
        data={"device_name": device_name},
    )
    return cid, options


def add_device_verify(
    db: Session,
    settings: Settings,
    principal: Principal,
    *,
    challenge_id: uuid.UUID,
    credential: dict[str, Any],
) -> Device:
    """Finish registering another passkey for the signed-in owner (step-up)."""
    require_recent_auth(settings, principal)
    row = _consume_challenge(db, challenge_id, PURPOSE_ADD_DEVICE)
    if row.owner_id != principal.user_id:
        raise AuthError("challenge belongs to another owner")
    verified = _verify_registration(settings, credential, row.challenge)
    device = _add_device(db, principal.user_id, row.data["device_name"], verified)
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="auth.device.add",
        target=Ref.of("device", device.id),
        details={"from_device": ref(principal.device_id)},
    )
    return device


def _verify_registration(
    settings: Settings, credential: dict[str, Any], challenge: bytes
) -> Any:
    try:
        return verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=settings.rp_id,
            expected_origin=settings.allowed_origins,
            require_user_verification=True,
        )
    except _WEBAUTHN_ERRORS as exc:
        raise AuthError("registration verification failed") from exc


def _ensure_credential_free(db: Session, credential_id: bytes) -> None:
    taken = db.scalar(select(exists().where(Device.credential_id == credential_id)))
    if taken:
        raise AuthError("credential already registered")


def _add_device(db: Session, owner_id: uuid.UUID, name: str, verified: Any) -> Device:
    _ensure_credential_free(db, verified.credential_id)
    device = Device(
        owner_id=owner_id,
        name=name,
        credential_id=verified.credential_id,
        public_key=verified.credential_public_key,
        sign_count=verified.sign_count,
    )
    db.add(device)
    db.flush()
    return device


# --- login -----------------------------------------------------------------


def login_options(db: Session, settings: Settings) -> tuple[uuid.UUID, str]:
    """Issue a login challenge for a discoverable credential."""
    options = generate_authentication_options(
        rp_id=settings.rp_id,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    cid = _store_challenge(
        db,
        settings,
        purpose=PURPOSE_LOGIN,
        challenge=options.challenge,
        owner_id=None,
        data={},
    )
    return cid, options_to_json(options)


def login_verify(
    db: Session,
    settings: Settings,
    *,
    challenge_id: uuid.UUID,
    credential: dict[str, Any],
    jkt: str,
    kept: bool = False,
) -> IssuedSession:
    """Verify a passkey assertion and start a device-bound session; ``kept``
    when the owner chose "Keep me signed in on this device" (ADR 0041)."""
    row = _consume_challenge(db, challenge_id, PURPOSE_LOGIN)
    device = _verify_assertion(
        db, settings, row, credential, owner_id=None, failed_action="auth.login.failed"
    )
    session = _issue_session(db, settings, device, jkt=jkt, kept=kept)
    audit.append(
        db,
        owner_id=device.owner_id,
        actor=f"user:{device.owner_id}",
        action="auth.login",
        target=Ref.of("device", device.id),
        details={"kept": kept},
    )
    return session


def _verify_assertion(
    db: Session,
    settings: Settings,
    row: AuthChallenge,
    credential: dict[str, Any],
    *,
    owner_id: uuid.UUID | None,
    failed_action: str,
) -> Device:
    """Check a passkey assertion against a non-revoked device; bump its counter.

    With ``owner_id`` set, the device must belong to that owner (step-up).
    """
    try:
        parsed = parse_authentication_credential_json(json.dumps(credential))
    except _WEBAUTHN_ERRORS as exc:
        raise AuthError("malformed credential") from exc
    device = db.scalar(
        select(Device).where(Device.credential_id == parsed.raw_id).with_for_update()
    )
    if device is None or device.revoked_at is not None:
        raise AuthError("unknown or revoked device")
    if owner_id is not None and device.owner_id != owner_id:
        raise AuthError("device belongs to another owner")
    try:
        verified = verify_authentication_response(
            credential=parsed,
            expected_challenge=row.challenge,
            expected_rp_id=settings.rp_id,
            expected_origin=settings.allowed_origins,
            credential_public_key=device.public_key,
            credential_current_sign_count=device.sign_count,
            require_user_verification=True,
        )
    except _WEBAUTHN_ERRORS as exc:
        audit.append(
            db,
            owner_id=device.owner_id,
            actor="system",
            action=failed_action,
            target=Ref.of("device", device.id),
            details={"reason": "assertion rejected"},
        )
        raise AuthError("assertion verification failed") from exc
    device.sign_count = verified.new_sign_count
    device.last_used_at = _now()
    return device


# --- step-up (fresh passkey proof for sensitive actions) ----------------------


def require_recent_auth(settings: Settings, principal: Principal) -> None:
    """Raise :class:`StepUpRequiredError` unless the session proved a passkey recently.

    Guards actions a stolen bearer token must not be able to do on its own:
    adding a passkey, revoking devices, turning the kill switch off.
    """
    age = (_now() - principal.authenticated_at).total_seconds()
    if age > settings.step_up_window_seconds:
        raise StepUpRequiredError


def step_up_options(
    db: Session, settings: Settings, principal: Principal
) -> tuple[uuid.UUID, str]:
    """Challenge the signed-in owner to use one of their own passkeys."""
    creds = list(
        db.scalars(
            select(Device.credential_id).where(
                Device.owner_id == principal.user_id, Device.revoked_at.is_(None)
            )
        )
    )
    options = generate_authentication_options(
        rp_id=settings.rp_id,
        user_verification=UserVerificationRequirement.REQUIRED,
        allow_credentials=[PublicKeyCredentialDescriptor(id=c) for c in creds],
    )
    cid = _store_challenge(
        db,
        settings,
        purpose=PURPOSE_STEP_UP,
        challenge=options.challenge,
        owner_id=principal.user_id,
        data={"session_id": str(principal.session_id)},
    )
    return cid, options_to_json(options)


def step_up_verify(
    db: Session,
    settings: Settings,
    principal: Principal,
    *,
    challenge_id: uuid.UUID,
    credential: dict[str, Any],
) -> None:
    """Verify the owner's passkey and mark the current session freshly verified."""
    row = _consume_challenge(db, challenge_id, PURPOSE_STEP_UP)
    if row.owner_id != principal.user_id or row.data.get("session_id") != str(
        principal.session_id
    ):
        raise AuthError("step-up challenge belongs to another session")
    device = _verify_assertion(
        db,
        settings,
        row,
        credential,
        owner_id=principal.user_id,
        failed_action="auth.step_up.failed",
    )
    db.execute(
        update(AuthSession)
        .where(AuthSession.id == principal.session_id)
        .values(authenticated_at=_now())
    )
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="auth.step_up",
        target=Ref.of("session", principal.session_id),
        details={"device": ref(device.id)},
    )


# --- sessions and devices ---------------------------------------------------


def authenticate(
    db: Session,
    token: str,
    *,
    idle_hours: int,
    kept_idle_hours: int,
    now: datetime | None = None,
) -> Principal:
    """Resolve a session token to a principal, or raise :class:`AuthError`.

    Refused: unknown, revoked or expired sessions, sessions idle for longer
    than ``idle_hours`` (``kept_idle_hours`` for a kept session, ADR 0041;
    the expiry stays absolute either way), and sessions bound to no client
    key (from before #17). The caller must still check the request's proof
    against ``Principal.jkt``.
    """
    now = now or _now()
    row = db.execute(
        select(AuthSession, Device)
        .join(Device, Device.id == AuthSession.device_id)
        .where(AuthSession.token_hash == hash_token(token))
    ).first()
    if row is None:
        raise AuthError("unknown session")
    session, device = row
    if session.revoked_at is not None or session.expires_at <= now:
        raise AuthError("session revoked or expired")
    idle = kept_idle_hours if session.kept else idle_hours
    if session.last_seen_at + timedelta(hours=idle) <= now:
        raise AuthError("session idle too long")
    if not session.jkt:
        raise AuthError("session is not bound to a client key")
    if device.revoked_at is not None or device.owner_id != session.owner_id:
        raise AuthError("device revoked")
    return Principal(
        user_id=session.owner_id,
        device_id=device.id,
        session_id=session.id,
        authenticated_at=session.authenticated_at,
        jkt=session.jkt,
        kept=session.kept,
    )


def logout(db: Session, principal: Principal) -> None:
    """Revoke the current session and stop push on its device (a signed-out
    browser, e.g. a shared one, must not keep getting alerts)."""
    db.execute(
        update(AuthSession)
        .where(AuthSession.id == principal.session_id)
        .values(revoked_at=_now())
    )
    db.execute(
        delete(PushSubscription).where(
            PushSubscription.owner_id == principal.user_id,
            PushSubscription.device_id == principal.device_id,
        )
    )
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="auth.logout",
        target=Ref.of("session", principal.session_id),
    )


def list_devices(db: Session, principal: Principal) -> list[Device]:
    """The owner's devices, newest first."""
    return list(
        db.scalars(
            select(Device)
            .where(Device.owner_id == principal.user_id)
            .order_by(Device.created_at.desc())
        )
    )


def lock_link_starts(db: Session, owner_id: uuid.UUID) -> None:
    """Hold this owner's link-start lock until the transaction ends (#45).
    Link starts take it, and so do device revokes, before anything else:
    a start never races a revoke of its own device (#240 review)."""
    digest = hashlib.sha256(b"jarvis link start:" + owner_id.bytes).digest()
    key = int.from_bytes(digest[:8], "big", signed=True)
    db.execute(select(func.pg_advisory_xact_lock(key)))


def revoke_device(
    db: Session, settings: Settings, principal: Principal, device_id: uuid.UUID
) -> bool:
    """Revoke one of the owner's devices, all its sessions and the links it
    started that still wait (#240).

    Needs a recent passkey proof (step-up). Refuses to revoke the last active
    device (:class:`LastDeviceError`), which would lock the owner out.
    Returns False if the device doesn't exist or belongs to someone else
    (callers answer 404 either way, so ids of other owners don't leak).
    """
    require_recent_auth(settings, principal)
    # First, like a link start: the two then lock in the same order.
    lock_link_starts(db, principal.user_id)
    # Lock every device of this owner, always in id order, before counting:
    # two concurrent revokes can't both see "2 active" and remove the last
    # one, and can't deadlock by locking their targets first.
    devices = db.scalars(
        select(Device)
        .where(Device.owner_id == principal.user_id)
        .order_by(Device.id)
        .with_for_update()
    ).all()
    device = next((d for d in devices if d.id == device_id), None)
    if device is None:
        return False
    if device.revoked_at is None:
        active = [d for d in devices if d.revoked_at is None]
        if len(active) <= 1:
            raise LastDeviceError
    now = _now()
    if device.revoked_at is None:
        device.revoked_at = now
    db.execute(
        update(AuthSession)
        .where(AuthSession.device_id == device.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    # A revoked device must stop receiving notifications (#32).
    db.execute(delete(PushSubscription).where(PushSubscription.device_id == device.id))
    # ...and the links it started end with it (#240). Before any audit entry:
    # link routes lock a link row and then the owner's audit lock, so taking
    # the audit lock first here could deadlock with them (#495 review).
    # Imported here: the link module builds on this one.
    from jarvis_core.auth.link import cancel_started_by

    cancel_started_by(db, principal.user_id, device.id, principal.actor)
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="auth.device.revoke",
        target=Ref.of("device", device.id),
        details={"from_device": ref(principal.device_id)},
    )
    return True


def end_kept_sessions(db: Session, principal: Principal, *, reason: str) -> int:
    """The kill switch or stop-all went on (ADR 0041): every other kept
    session of the owner ends now, and the caller's own stops being kept (normal idle
    limit; the app drops its stored copy). Returns how many ended."""
    now = _now()
    ended = db.scalars(
        update(AuthSession)
        .where(
            AuthSession.owner_id == principal.user_id,
            AuthSession.kept.is_(True),
            AuthSession.revoked_at.is_(None),
            AuthSession.id != principal.session_id,
        )
        .values(revoked_at=now)
        .returning(AuthSession.id)
    ).all()
    db.execute(
        update(AuthSession)
        .where(AuthSession.id == principal.session_id)
        .values(kept=False)
    )
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="auth.sessions.revoked",
        target=Ref.of("user", principal.user_id),
        details={"reason": reason, "count": len(ended)},
        now=now,
    )
    return len(ended)
