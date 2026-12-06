"""Hand-off routes for native passkey ceremonies (ADR 0023, #263).

**Protected path** (auth and approvals, rule 11). See
:mod:`jarvis_core.auth.handoff` for the design.

* ``POST /auth/handoff/start`` (session, the native app): start a step-up or
  an approval in the browser sheet.
* Public, for the page in the browser sheet, authorised only by the one-time
  token in the URL fragment and rate limited like the link routes:
  ``view``, ``options``, ``verify`` (step-up and approve) and
  ``link/verify`` (the link flow, binding the pending link to the app's key).
* ``POST /auth/handoff/claim`` (public, a DPoP proof from the app's key):
  the app proves it started the hand-off and gets the outcome.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from jarvis_core import approvals
from jarvis_core.auth import handoff, service
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    check_proof,
    fail_unauthorized,
    record_proof,
    require_principal,
)
from jarvis_core.auth.ratelimit import CEREMONY, LINK, LINK_POLL, rate_limited
from jarvis_core.auth.routes import CeremonyOut, VerifyIn
from jarvis_core.db.models import Approval

public_router = APIRouter(prefix="/auth/handoff", tags=["auth"])
protected_router = APIRouter(
    prefix="/auth/handoff", dependencies=[Depends(require_principal)]
)
CeremonyLimit = [Depends(rate_limited(CEREMONY))]
LinkLimit = [Depends(rate_limited(LINK))]
# The claim needs the result code, the verifier and the key: not a guessable
# credential, so the looser polling bucket (a strict one would refuse a busy
# owner's own approvals after they went through).
ClaimLimit = [Depends(rate_limited(LINK_POLL))]

Token = Annotated[str, Field(min_length=16, max_length=128)]
B64_256 = Annotated[
    str, Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")
]

_APPROVAL_ERRORS = {
    "not_found": status.HTTP_404_NOT_FOUND,
    "not_pending": status.HTTP_409_CONFLICT,
    "expired": status.HTTP_409_CONFLICT,
    "not_executable": status.HTTP_409_CONFLICT,
}


class StartIn(BaseModel):
    """The app's step-up or approval, and the S256 hash of its verifier."""

    kind: Literal["step_up", "approve"]
    verifier_hash: B64_256
    approval_id: uuid.UUID | None = None


class StartOut(BaseModel):
    """The ceremony URL's token: put in the fragment, shown once."""

    token: str
    expires_at: datetime


class TokenIn(BaseModel):
    token: Token


class ViewOut(BaseModel):
    """What the page says it is doing. For an approval: what the owner is
    approving (the same fields as the approval card)."""

    kind: str
    action: str | None = None
    summary: str | None = None
    risk: str | None = None
    payload: dict[str, Any] | None = None


class OptionsOut(CeremonyOut):
    """The WebAuthn options; for an approval also the exact payload signed."""

    payload: dict[str, Any] | None = None


class HandoffVerifyIn(VerifyIn):
    token: Token


class LinkVerifyIn(VerifyIn):
    """The link's passkey step for the native app: its key and verifier hash
    come from the ceremony URL's fragment."""

    jkt: B64_256
    verifier_hash: B64_256


class ResultOut(BaseModel):
    """The one-time result code for the redirect to the app."""

    result_code: str


class ClaimIn(BaseModel):
    result_code: Token
    verifier: Annotated[str, Field(min_length=43, max_length=128)]


class ClaimOut(BaseModel):
    """The outcome for the app. ``link``: the link id and the match number
    the app shows (the owner types it on a signed-in device)."""

    kind: str
    link_id: uuid.UUID | None = None
    match: str | None = None
    approval_id: uuid.UUID | None = None


def _gone() -> HTTPException:
    # One answer for unknown, used, expired and ended hand-offs.
    return HTTPException(status.HTTP_410_GONE, "handoff_ended")


@protected_router.post("/start")
def start(body: StartIn, principal: CurrentPrincipal, db: DbSession) -> StartOut:
    """The native app starts a step-up or an approval in the browser sheet."""
    if body.kind == "approve":
        row = db.get(Approval, body.approval_id) if body.approval_id else None
        if row is None or row.owner_id != principal.user_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    try:
        started = handoff.start(
            db,
            principal,
            kind=body.kind,
            verifier_hash=body.verifier_hash,
            approval_id=body.approval_id if body.kind == "approve" else None,
        )
    except handoff.HandoffError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.code) from None
    return StartOut(token=started.token, expires_at=started.expires_at)


@public_router.post("/view", dependencies=CeremonyLimit)
def view(body: TokenIn, db: DbSession, settings: SettingsDep) -> ViewOut:
    """What the ceremony is for, so the page can say it before the prompt."""
    try:
        row, principal = handoff.for_ceremony(
            db, body.token, idle_hours=settings.session_idle_hours
        )
    except handoff.HandoffError:
        raise _gone() from None
    if row.kind != "approve":
        return ViewOut(kind=row.kind)
    approval = db.get(Approval, row.approval_id)
    if approval is None or approval.owner_id != principal.user_id:
        raise _gone()
    return ViewOut(
        kind=row.kind,
        action=approval.action,
        summary=approval.summary,
        risk=approval.risk,
        payload=json.loads(approval.payload) if approval.payload else None,
    )


@public_router.post("/options", dependencies=CeremonyLimit)
def options(body: TokenIn, db: DbSession, settings: SettingsDep) -> OptionsOut:
    """A passkey challenge for the app's session: a step-up, or the approval's
    proposal hash (ADR 0022), exactly as the web app gets it."""
    try:
        row, principal = handoff.for_ceremony(
            db, body.token, idle_hours=settings.session_idle_hours
        )
    except handoff.HandoffError:
        raise _gone() from None
    if row.kind == "step_up":
        cid, opts = service.step_up_options(db, settings, principal)
        return OptionsOut(challenge_id=cid, options=json.loads(opts))
    assert row.approval_id is not None  # noqa: S101 - set at start for approve
    try:
        cid, opts = approvals.approve_options(db, settings, principal, row.approval_id)
    except approvals.ApprovalError as exc:
        handoff.fail(db, row, exc.code)
        db.commit()  # the refusal and its audit entries are kept
        raise HTTPException(
            _APPROVAL_ERRORS.get(exc.code, status.HTTP_400_BAD_REQUEST), exc.code
        ) from None
    approval = db.get(Approval, row.approval_id)
    payload = json.loads(approval.payload) if approval and approval.payload else None
    return OptionsOut(challenge_id=cid, options=json.loads(opts), payload=payload)


@public_router.post("/verify", dependencies=CeremonyLimit)
def verify(body: HandoffVerifyIn, db: DbSession, settings: SettingsDep) -> ResultOut:
    """The owner's passkey for the app's step-up or approval. On success the
    app's session is stepped up, or the approval is signed (the executor runs
    it as usual); the page gets the result code for the app."""
    try:
        row, principal = handoff.for_ceremony(
            db, body.token, idle_hours=settings.session_idle_hours
        )
    except handoff.HandoffError:
        raise _gone() from None
    try:
        if row.kind == "step_up":
            service.step_up_verify(
                db,
                settings,
                principal,
                challenge_id=body.challenge_id,
                credential=body.credential,
            )
        else:
            assert row.approval_id is not None  # noqa: S101
            approvals.approve_verify(
                db,
                settings,
                principal,
                approval_id=row.approval_id,
                challenge_id=body.challenge_id,
                credential=body.credential,
            )
    except service.AuthError:
        handoff.fail(db, row, "passkey")
        raise fail_unauthorized(db) from None
    except approvals.ApprovalError as exc:
        handoff.fail(db, row, exc.code)
        db.commit()  # the spent challenge, the refusal and its audit entries
        raise HTTPException(
            _APPROVAL_ERRORS.get(exc.code, status.HTTP_400_BAD_REQUEST), exc.code
        ) from None
    return ResultOut(result_code=handoff.finish(db, row))


@public_router.post("/link/verify", dependencies=LinkLimit)
def link_verify(body: LinkVerifyIn, db: DbSession, settings: SettingsDep) -> ResultOut:
    """The link's passkey step, run in the browser sheet for a native app: the
    pending link is bound to the app's key from the fragment. Only a result
    code comes back; the link id and the match number go to the app at claim."""
    try:
        code = handoff.link_verify(
            db,
            settings,
            challenge_id=body.challenge_id,
            credential=body.credential,
            jkt=body.jkt,
            verifier_hash=body.verifier_hash,
        )
    except (service.AuthError, handoff.HandoffError):
        raise fail_unauthorized(db) from None
    return ResultOut(result_code=code)


@public_router.post("/claim", dependencies=ClaimLimit)
def claim(
    body: ClaimIn, request: Request, db: DbSession, settings: SettingsDep
) -> ClaimOut:
    """The app, with the result code from the redirect, its verifier and a
    DPoP proof from the key it started with, gets the outcome. Single use."""
    proof = check_proof(request, settings, access_token=None, now=datetime.now(UTC))
    try:
        result = handoff.claim(
            db, result_code=body.result_code, verifier=body.verifier, jkt=proof.jkt
        )
    except handoff.HandoffError:
        db.commit()  # a refused claim ends the hand-off; keep that and its entry
        raise _gone() from None
    # The proof is spent like any other (no replay of this request). A
    # replayed proof ends the hand-off like any other refused claim.
    if not record_proof(db, result.owner_id, proof, datetime.now(UTC)):
        db.rollback()
        handoff.end_claimed(db, result_code=body.result_code, reason="replay")
        db.commit()
        raise _gone()
    return ClaimOut(
        kind=result.kind,
        link_id=result.link_id,
        match=result.match,
        approval_id=result.approval_id,
    )
