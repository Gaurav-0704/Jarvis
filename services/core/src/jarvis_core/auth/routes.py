"""Auth endpoints.

Public (no session, by necessity of the login ceremony):
``POST /auth/register/options|verify`` (also need the bootstrap token and
only work before the first owner exists), ``POST /auth/login/options|verify``
and ``POST /auth/recover/options|verify`` (a one-time recovery code, #16).
Every public route is rate limited per client IP and globally (#15).
Everything else requires a session (see :data:`protected_router`).

The three routes that create a session (register, login and recover
``/verify``) need a ``DPoP`` proof from the client's key; the session is
bound to that key (#17, ADR 0016).
"""

from __future__ import annotations

import hmac
import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Request,
    Response,
    status,
)
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select

from jarvis_core.auth import dpop, link, recovery, service
from jarvis_core.auth.deps import (
    UNAUTHORIZED,
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    check_proof,
    fail_unauthorized,
    record_proof,
    require_principal,
)
from jarvis_core.auth.ratelimit import (
    CEREMONY,
    LINK,
    LINK_CLAIM,
    LINK_CLAIM_CEILING,
    LINK_POLL,
    RECOVERY,
    client_key,
    enforce,
    rate_limited,
)
from jarvis_core.db.models import (
    DEFAULT_ASSISTANT_NAME,
    DeviceLink,
    User,
    UserSettings,
)
from jarvis_core.settings import Settings
from jarvis_core.settings_routes import ASSISTANT_NAME_PATTERN

public_router = APIRouter(prefix="/auth", tags=["auth"])
protected_router = APIRouter(dependencies=[Depends(require_principal)])

Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")]
CeremonyLimit = [Depends(rate_limited(CEREMONY))]
RecoveryLimit = [Depends(rate_limited(RECOVERY))]
LinkLimit = [Depends(rate_limited(LINK))]
# The new device's name is shown on a signed-in device: untrusted text, so
# the assistant-name character rules (letters, digits, marks, space . ' -).
LinkDeviceName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=64,
        pattern=ASSISTANT_NAME_PATTERN,
    ),
]


class RecoverOptionsIn(BaseModel):
    """Redeem a recovery code and start registering a new passkey."""

    # Loose shape here, checked in code, so a 422 never echoes a near-code.
    code: Annotated[str, Field(max_length=64)]
    device_name: Name


class RecoveryStatusOut(BaseModel):
    """Unused recovery codes left (never the codes themselves)."""

    remaining: int
    created_at: datetime | None


class RecoveryCodesOut(BaseModel):
    """A new set of recovery codes. Shown once; not stored anywhere."""

    codes: list[str]


class BootstrapOptionsIn(BaseModel):
    """Start first-owner registration."""

    display_name: Name
    device_name: Name


class DeviceOptionsIn(BaseModel):
    """Start registering another device."""

    device_name: Name


class CeremonyOut(BaseModel):
    """A challenge id plus WebAuthn options for the browser."""

    challenge_id: uuid.UUID
    options: dict[str, Any]


class VerifyIn(BaseModel):
    """The browser's WebAuthn response for a challenge."""

    challenge_id: uuid.UUID
    credential: dict[str, Any]


class KeepVerifyIn(VerifyIn):
    """A sign-in ceremony's response, and whether to keep this device signed
    in (ADR 0041). Never on recovery."""

    keep: bool = False


class SessionOut(BaseModel):
    """A new session token (shown once)."""

    token: str
    expires_at: datetime
    user_id: uuid.UUID
    device_id: uuid.UUID
    # "Keep me signed in on this device" (ADR 0041).
    kept: bool = False


class DeviceOut(BaseModel):
    """A device as listed to its owner."""

    id: uuid.UUID
    name: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    current: bool


class MeOut(BaseModel):
    """The signed-in owner."""

    user_id: uuid.UUID
    display_name: str
    assistant_name: str
    device_id: uuid.UUID
    # Whether this session is kept (ADR 0041): the app forgets its stored
    # copy when it isn't (e.g. after the kill switch).
    kept: bool = False


def _ceremony(cid: uuid.UUID, options_json: str) -> CeremonyOut:
    return CeremonyOut(challenge_id=cid, options=json.loads(options_json))


def _session_out(s: service.IssuedSession) -> SessionOut:
    return SessionOut(
        token=s.token,
        expires_at=s.expires_at,
        user_id=s.user_id,
        device_id=s.device_id,
        kept=s.kept,
    )


def _binding_proof(request: Request, settings: Settings) -> dpop.Proof:
    """The proof that binds a new session to the client's key (no token yet).
    Checked before the challenge is consumed."""
    return check_proof(request, settings, access_token=None, now=datetime.now(UTC))


def _claim_proof(
    request: Request, db: DbSession, settings: Settings, link_id: uuid.UUID
) -> dpop.Proof:
    """Rate limit a claim, then return its binding proof (#239).

    Every claim first counts against a high per-address ceiling and its
    global cap, so a flood is refused before the link lookup or the
    signature check. Then a claim
    that names an unexpired link with a key, signed by that key, counts
    against that link's own budget, so clients sharing one address can't use
    up each other's polling. Anything else (an unknown or expired link,
    another key, a bad proof) counts against the client address, as before.
    Within each case the answer is the same 401 or 429, whichever check
    fails first."""
    address = client_key(request)
    enforce(request, LINK_CLAIM_CEILING, address)
    row = db.execute(
        select(DeviceLink.jkt, DeviceLink.expires_at).where(DeviceLink.id == link_id)
    ).one_or_none()
    bound = row.jkt if row is not None and row.expires_at > datetime.now(UTC) else None
    if not bound:
        enforce(request, LINK_POLL, address)
        return _binding_proof(request, settings)
    try:
        proof = _binding_proof(request, settings)
    except HTTPException:
        # Counted, so a bad proof is a 429 over the address's limit.
        enforce(request, LINK_POLL, address)
        raise
    if hmac.compare_digest(proof.jkt, bound):
        enforce(request, LINK_CLAIM, str(link_id), use_global=False)
    else:
        enforce(request, LINK_POLL, address)
    return proof


def _spend(db: DbSession, issued: service.IssuedSession, proof: dpop.Proof) -> None:
    """Record the binding proof's jti (it can't create a second session)."""
    if not record_proof(db, issued.user_id, proof, datetime.now(UTC)):
        db.rollback()
        raise UNAUTHORIZED


# --- public ----------------------------------------------------------------


@public_router.post("/register/options", dependencies=CeremonyLimit)
def register_options(
    body: BootstrapOptionsIn,
    db: DbSession,
    settings: SettingsDep,
    x_bootstrap_token: Annotated[str | None, Header()] = None,
) -> CeremonyOut:
    """First-owner registration, step 1 (needs the bootstrap token)."""
    try:
        service.check_bootstrap(db, settings, x_bootstrap_token)
    except service.AuthError:
        raise fail_unauthorized(db) from None
    cid, options = service.bootstrap_options(
        db, settings, display_name=body.display_name, device_name=body.device_name
    )
    return _ceremony(cid, options)


@public_router.post("/register/verify", dependencies=CeremonyLimit)
def register_verify(
    body: KeepVerifyIn,
    request: Request,
    db: DbSession,
    settings: SettingsDep,
    x_bootstrap_token: Annotated[str | None, Header()] = None,
) -> SessionOut:
    """First-owner registration, step 2. Returns a session bound to the key
    that signed the request's proof."""
    proof = _binding_proof(request, settings)
    try:
        service.check_bootstrap(db, settings, x_bootstrap_token)
        issued = service.bootstrap_verify(
            db,
            settings,
            challenge_id=body.challenge_id,
            credential=body.credential,
            jkt=proof.jkt,
            kept=body.keep,
        )
    except service.AuthError:
        raise fail_unauthorized(db) from None
    _spend(db, issued, proof)
    return _session_out(issued)


@public_router.post("/login/options", dependencies=CeremonyLimit)
def login_options(db: DbSession, settings: SettingsDep) -> CeremonyOut:
    """Login step 1: a single-use challenge."""
    cid, options = service.login_options(db, settings)
    return _ceremony(cid, options)


@public_router.post("/login/verify", dependencies=CeremonyLimit)
def login_verify(
    body: KeepVerifyIn, request: Request, db: DbSession, settings: SettingsDep
) -> SessionOut:
    """Login step 2: verify the passkey assertion, return a session bound to
    the key that signed the request's proof."""
    proof = _binding_proof(request, settings)
    try:
        issued = service.login_verify(
            db,
            settings,
            challenge_id=body.challenge_id,
            credential=body.credential,
            jkt=proof.jkt,
            kept=body.keep,
        )
    except service.AuthError:
        raise fail_unauthorized(db) from None
    _spend(db, issued, proof)
    return _session_out(issued)


@public_router.post("/recover/options", dependencies=RecoveryLimit)
def recover_options(
    body: RecoverOptionsIn, db: DbSession, settings: SettingsDep
) -> CeremonyOut:
    """Recovery step 1: spend a recovery code, get a registration challenge.

    Every refusal is the same 401. The code is spent even if step 2 fails.
    """
    try:
        cid, options = recovery.redeem_options(
            db, settings, code=body.code, device_name=body.device_name
        )
    except service.AuthError:
        raise fail_unauthorized(db) from None
    return _ceremony(cid, options)


@public_router.post("/recover/verify", dependencies=CeremonyLimit)
def recover_verify(
    body: VerifyIn, request: Request, db: DbSession, settings: SettingsDep
) -> SessionOut:
    """Recovery step 2: register the new passkey, end every old session, and
    return a session bound to the key that signed the request's proof."""
    proof = _binding_proof(request, settings)
    try:
        issued = recovery.recover_verify(
            db,
            settings,
            challenge_id=body.challenge_id,
            credential=body.credential,
            jkt=proof.jkt,
        )
    except service.AuthError:
        raise fail_unauthorized(db) from None
    _spend(db, issued, proof)
    return _session_out(issued)


# --- protected ---------------------------------------------------------------


@protected_router.get("/auth/recovery-codes")
def recovery_status(principal: CurrentPrincipal, db: DbSession) -> RecoveryStatusOut:
    """How many unused recovery codes the owner has left."""
    status_ = recovery.code_status(db, principal.user_id)
    return RecoveryStatusOut(remaining=status_.remaining, created_at=status_.created_at)


@protected_router.post("/auth/recovery-codes")
def new_recovery_codes(
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
    response: Response,
) -> RecoveryCodesOut:
    """Replace the recovery codes with a new set (step-up). Shown once."""
    response.headers["Cache-Control"] = "no-store"
    return RecoveryCodesOut(codes=recovery.issue_codes(db, settings, principal))


@protected_router.get("/auth/me")
def me(principal: CurrentPrincipal, db: DbSession) -> MeOut:
    """Who am I."""
    user = db.get(User, principal.user_id)
    prefs = db.query(UserSettings).filter_by(owner_id=principal.user_id).one_or_none()
    if user is None:  # pragma: no cover - session implies user
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
    return MeOut(
        user_id=user.id,
        display_name=user.display_name,
        assistant_name=prefs.assistant_name if prefs else DEFAULT_ASSISTANT_NAME,
        device_id=principal.device_id,
        kept=principal.kept,
    )


@protected_router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(principal: CurrentPrincipal, db: DbSession) -> None:
    """End the current session."""
    service.logout(db, principal)


@protected_router.get("/auth/devices")
def list_devices(principal: CurrentPrincipal, db: DbSession) -> list[DeviceOut]:
    """The owner's devices."""
    return [
        DeviceOut(
            id=d.id,
            name=d.name,
            created_at=d.created_at,
            last_used_at=d.last_used_at,
            revoked_at=d.revoked_at,
            current=d.id == principal.device_id,
        )
        for d in service.list_devices(db, principal)
    ]


@protected_router.post("/auth/devices/options")
def add_device_options(
    body: DeviceOptionsIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> CeremonyOut:
    """Register another passkey, step 1."""
    cid, options = service.add_device_options(
        db, settings, principal, device_name=body.device_name
    )
    return _ceremony(cid, options)


@protected_router.post("/auth/devices/verify")
def add_device_verify(
    body: VerifyIn, principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> DeviceOut:
    """Register another passkey, step 2."""
    try:
        device = service.add_device_verify(
            db,
            settings,
            principal,
            challenge_id=body.challenge_id,
            credential=body.credential,
        )
    except service.AuthError:
        db.commit()
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "registration failed"
        ) from None
    return DeviceOut(
        id=device.id,
        name=device.name,
        created_at=device.created_at,
        last_used_at=None,
        revoked_at=None,
        current=False,
    )


@protected_router.delete(
    "/auth/devices/{device_id}", status_code=status.HTTP_204_NO_CONTENT
)
def revoke_device(
    device_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> None:
    """Revoke a device and every session on it (step-up; not the last device)."""
    if not service.revoke_device(db, settings, principal, device_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")


@protected_router.post("/auth/step-up/options")
def step_up_options(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> CeremonyOut:
    """Step-up, step 1: challenge one of the owner's own passkeys."""
    cid, options = service.step_up_options(db, settings, principal)
    return _ceremony(cid, options)


@protected_router.post("/auth/step-up/verify", status_code=status.HTTP_204_NO_CONTENT)
def step_up_verify(
    body: VerifyIn, principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> None:
    """Step-up, step 2: verify; this session counts as freshly authenticated."""
    try:
        service.step_up_verify(
            db,
            settings,
            principal,
            challenge_id=body.challenge_id,
            credential=body.credential,
        )
    except service.AuthError:
        db.commit()  # keep the consumed challenge and the failure audit entry
        raise HTTPException(status.HTTP_403_FORBIDDEN, "step-up failed") from None


# --- link a new device (#45, ADR 0032) -----------------------------------------


class LinkOptionsIn(BaseModel):
    """The new device redeems a link code and starts registering a passkey."""

    # Loose shape here, checked in code, so a 422 never echoes a near-code.
    code: Annotated[str, Field(max_length=64)]
    device_name: LinkDeviceName


class LinkVerifiedOut(BaseModel):
    """The new device waits: the owner confirms on a signed-in device."""

    link_id: uuid.UUID
    match: str


class LinkClaimIn(BaseModel):
    """The new device asks whether the owner confirmed it."""

    link_id: uuid.UUID
    # Keep the new device signed in (ADR 0041).
    keep: bool = False


class LinkWaitingOut(BaseModel):
    """Not yet confirmed (202), or over (410): "ended" (refused, expired,
    revoked) or "added" (confirmed, but the claim window passed: sign in
    with the new passkey). ``detail`` repeats it for clients that read it."""

    status: str
    detail: str


class LinkConfirmIn(BaseModel):
    """The number the new device shows, typed on the signed-in device."""

    match: Annotated[str, Field(min_length=6, max_length=11)]


class LinkStartOut(BaseModel):
    """A new link code: shown once, never stored."""

    link_id: uuid.UUID
    code: str
    expires_at: datetime


class LinkStatusOut(BaseModel):
    """A link as the owner's signed-in device sees it."""

    link_id: uuid.UUID
    status: str
    device_name: str | None
    match: str | None
    expires_at: datetime


@public_router.post("/link/options", dependencies=LinkLimit)
def link_options(
    body: LinkOptionsIn, db: DbSession, settings: SettingsDep
) -> CeremonyOut:
    """New device, step 1: spend the link code, get a registration challenge.
    Every refusal is the same 401, except a correct code that was already
    used (409 ``code_already_used``): another device holds it, the waiting
    link is closed, and nothing must be confirmed."""
    try:
        cid, options = link.redeem_options(
            db, settings, code=body.code, device_name=body.device_name
        )
    except link.CodeReusedError:
        db.commit()  # keep the closed link and the audit entry
        raise HTTPException(status.HTTP_409_CONFLICT, "code_already_used") from None
    except service.AuthError:
        raise fail_unauthorized(db) from None
    return _ceremony(cid, options)


@public_router.post("/link/verify", dependencies=CeremonyLimit)
def link_verify(
    body: VerifyIn, request: Request, db: DbSession, settings: SettingsDep
) -> LinkVerifiedOut:
    """New device, step 2: register the passkey (pending until the owner
    confirms) and commit to the key that signed this request's proof."""
    proof = _binding_proof(request, settings)
    try:
        link_id, match = link.verify(
            db,
            settings,
            challenge_id=body.challenge_id,
            credential=body.credential,
            jkt=proof.jkt,
        )
    except service.AuthError:
        raise fail_unauthorized(db) from None
    owner = db.scalar(select(DeviceLink.owner_id).where(DeviceLink.id == link_id))
    if owner is None or not record_proof(db, owner, proof, datetime.now(UTC)):
        db.rollback()  # a replayed proof commits nothing
        raise UNAUTHORIZED
    return LinkVerifiedOut(link_id=link_id, match=match)


@public_router.post("/link/claim", response_model=None)
def link_claim(
    body: LinkClaimIn,
    request: Request,
    response: Response,
    db: DbSession,
    settings: SettingsDep,
) -> SessionOut | LinkWaitingOut:
    """New device, step 3: with a proof from the same key as step 2, a
    session once the owner confirmed (202 while waiting, 410 when ended).
    Rate limited per link or per address (see :func:`_claim_proof`)."""
    proof = _claim_proof(request, db, settings, body.link_id)
    try:
        result = link.claim(
            db, settings, link_id=body.link_id, jkt=proof.jkt, kept=body.keep
        )
    except service.AuthError:
        raise fail_unauthorized(db) from None
    owner = db.scalar(select(DeviceLink.owner_id).where(DeviceLink.id == body.link_id))
    if owner is None or not record_proof(db, owner, proof, datetime.now(UTC)):
        db.rollback()
        raise UNAUTHORIZED
    if result.state == "signed_in" and result.session is not None:
        response.headers["Cache-Control"] = "no-store"
        return _session_out(result.session)
    response.status_code = (
        status.HTTP_202_ACCEPTED if result.state == "waiting" else status.HTTP_410_GONE
    )
    return LinkWaitingOut(status=result.state, detail=result.state)


@protected_router.post("/auth/links")
def start_link(
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
    response: Response,
) -> LinkStartOut:
    """Start linking a new device (step-up). The code is shown once."""
    response.headers["Cache-Control"] = "no-store"
    try:
        started = link.start(db, settings, principal)
    except service.AuthError:
        raise UNAUTHORIZED from None  # its device was revoked meanwhile (#240)
    return LinkStartOut(
        link_id=started.link_id, code=started.code, expires_at=started.expires_at
    )


@protected_router.get("/auth/links/{link_id}")
def link_status(
    link_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> LinkStatusOut:
    """Where a link stands: waiting for the code, for the passkey, or for you."""
    try:
        s = link.status(db, principal, link_id)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from None
    return LinkStatusOut(
        link_id=s.link_id,
        status=s.status,
        device_name=s.device_name,
        match=s.match,
        expires_at=s.expires_at,
    )


@protected_router.post(
    "/auth/links/{link_id}/confirm", status_code=status.HTTP_204_NO_CONTENT
)
def confirm_link(
    link_id: uuid.UUID,
    body: LinkConfirmIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> None:
    """Add the new device (step-up), only with the number it shows typed in.
    A wrong number is 400 ``match_wrong`` (tries left in the header); after
    the last try the link closes."""
    try:
        link.confirm(db, settings, principal, link_id, typed_match=body.match)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from None
    except link.MatchMismatchError as exc:
        db.commit()  # keep the counted try (and a closed link)
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "match_wrong",
            headers={"X-Tries-Left": str(exc.tries_left)},
        ) from None
    except service.AuthError:
        raise HTTPException(status.HTTP_409_CONFLICT, "link_not_waiting") from None


@protected_router.delete(
    "/auth/links/{link_id}", status_code=status.HTTP_204_NO_CONTENT
)
def reject_link(link_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession) -> None:
    """Refuse the new device and end the link (no step-up)."""
    try:
        link.reject(db, principal, link_id)
    except LookupError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from None
