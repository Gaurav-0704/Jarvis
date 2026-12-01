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
from pydantic import BaseModel, Field

from jarvis_core.auth import dpop, recovery, service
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
from jarvis_core.auth.ratelimit import CEREMONY, RECOVERY, rate_limited
from jarvis_core.db.models import DEFAULT_ASSISTANT_NAME, User, UserSettings
from jarvis_core.settings import Settings

public_router = APIRouter(prefix="/auth", tags=["auth"])
protected_router = APIRouter(dependencies=[Depends(require_principal)])

Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")]
CeremonyLimit = [Depends(rate_limited(CEREMONY))]
RecoveryLimit = [Depends(rate_limited(RECOVERY))]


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


class SessionOut(BaseModel):
    """A new session token (shown once)."""

    token: str
    expires_at: datetime
    user_id: uuid.UUID
    device_id: uuid.UUID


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


def _ceremony(cid: uuid.UUID, options_json: str) -> CeremonyOut:
    return CeremonyOut(challenge_id=cid, options=json.loads(options_json))


def _session_out(s: service.IssuedSession) -> SessionOut:
    return SessionOut(
        token=s.token, expires_at=s.expires_at, user_id=s.user_id, device_id=s.device_id
    )


def _binding_proof(request: Request, settings: Settings) -> dpop.Proof:
    """The proof that binds a new session to the client's key (no token yet).
    Checked before the challenge is consumed."""
    return check_proof(request, settings, access_token=None, now=datetime.now(UTC))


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
    body: VerifyIn,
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
    body: VerifyIn, request: Request, db: DbSession, settings: SettingsDep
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
