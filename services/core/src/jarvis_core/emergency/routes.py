"""Emergency calls: the owner's number and standing approval (Phase 8,
ADR 0038). Every route needs a session; setting a number needs a recent
passkey check (step-up).

* ``GET /emergency``: the state (number set or verified, never shown in full;
  the standing approval; whether a provider is configured; recent calls).
* ``PUT /emergency/number``: a new number (step-up). It ends any standing
  approval and proposes the verification call, which the owner approves
  with a passkey in Approvals like any outbound action.
* ``POST /emergency/number/verify``: the code the call spoke.
* ``POST /emergency/standing``: propose the standing approval for the
  verified number; the owner signs it with a passkey in Approvals.
* ``DELETE /emergency/standing``: withdraw it at once (no passkey).

No route places a call: only the executor does (rule 1).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from jarvis_core import approvals
from jarvis_core.actions import CALLING_KINDS, StandingCallRule
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.auth.service import require_recent_auth
from jarvis_core.db.models import Approval, EmergencyCall
from jarvis_core.emergency import numbers

router = APIRouter(
    prefix="/emergency", tags=["emergency"], dependencies=[Depends(require_principal)]
)
ACTION = "call.owner_emergency"
STANDING_TTL = timedelta(days=365)
_ERRORS = {
    "bad_number": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "no_number": status.HTTP_409_CONFLICT,
    "not_verified": status.HTTP_409_CONFLICT,
    "no_code": status.HTTP_409_CONFLICT,
    "wrong_code": status.HTTP_400_BAD_REQUEST,
}


def masked(number: str) -> str:
    """The number as the approval cards show it: the last two digits only
    (``+•• •••• ••12``), enough to recognise it, never the whole number."""
    return f"+•• •••• ••{number[-2:]}"


def _fail(exc: numbers.EmergencyError) -> HTTPException:
    return HTTPException(_ERRORS.get(exc.code, status.HTTP_400_BAD_REQUEST), exc.code)


class CallOut(BaseModel):
    """One call: when, and how it ended. No number."""

    created_at: datetime
    status: str
    reason: str | None


class EmergencyOut(BaseModel):
    """The owner's emergency-call state."""

    number_set: bool
    number_verified: bool
    number_ending: str | None  # the last two digits, to recognise it
    standing_status: str | None  # pending, approved, or None
    standing_approval_id: uuid.UUID | None
    provider_configured: bool
    calls: list[CallOut]


@router.get("")
def get_state(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> EmergencyOut:
    """The signed-in owner's emergency-call state."""
    number = numbers.active_number(db, principal.user_id)
    standing = db.scalar(
        select(Approval)
        .where(
            Approval.owner_id == principal.user_id,
            Approval.action == ACTION,
            Approval.mode == "standing",
            Approval.status.in_(("pending", "approved")),
        )
        .order_by(Approval.created_at.desc())
        .limit(1)
    )
    calls = db.scalars(
        select(EmergencyCall)
        .where(EmergencyCall.owner_id == principal.user_id)
        .order_by(EmergencyCall.created_at.desc())
        .limit(20)
    ).all()
    return EmergencyOut(
        number_set=number is not None,
        number_verified=number is not None and number.verified_at is not None,
        number_ending=number.number[-2:] if number is not None else None,
        standing_status=standing.status if standing is not None else None,
        standing_approval_id=standing.id if standing is not None else None,
        provider_configured=settings.telephony_provider is not None,
        calls=[
            CallOut(created_at=c.created_at, status=c.status, reason=c.reason)
            for c in calls
        ],
    )


class NumberIn(BaseModel):
    """The owner's own phone number, international format (+15551234567)."""

    number: str = Field(min_length=8, max_length=16)


class ProposedOut(BaseModel):
    """The approval the owner now signs in Approvals."""

    approval_id: uuid.UUID


@router.put("/number")
def set_number(
    body: NumberIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ProposedOut:
    """Set (or replace) the number: step-up, then the verification call is
    proposed for the owner's passkey approval."""
    require_recent_auth(settings, principal)
    now = datetime.now(UTC)
    # The old number's standing approval and any pending verification call.
    approvals.withdraw_open(db, principal.user_id, principal.actor, ACTION, now)
    approvals.withdraw_open(
        db, principal.user_id, principal.actor, "call.owner_verify", now
    )
    try:
        number = numbers.add_number(
            db, principal.user_id, principal.actor, body.number, now
        )
    except numbers.EmergencyError as exc:
        raise _fail(exc) from None
    row = approvals.propose(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="call.owner_verify",
        payload={"number_id": str(number.id)},
        summary=(
            f"Call your new emergency number ({masked(number.number)}) once "
            "to speak a verification code."
        ),
        target=f"emergency_number:{number.id}",
        source_ref=None,
        now=now,
        ttl=timedelta(hours=1),
    )
    return ProposedOut(approval_id=row.id)


class CodeIn(BaseModel):
    """The six digits the call spoke."""

    code: str = Field(min_length=6, max_length=6)


@router.post("/number/verify", status_code=status.HTTP_204_NO_CONTENT)
def verify_number(body: CodeIn, principal: CurrentPrincipal, db: DbSession) -> Response:
    """Confirm the number with the spoken code."""
    try:
        numbers.verify_code(
            db, principal.user_id, principal.actor, body.code, datetime.now(UTC)
        )
    except numbers.EmergencyError as exc:
        db.commit()  # the counted try and its audit entry are kept
        raise _fail(exc) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/standing")
def propose_standing(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> ProposedOut:
    """Propose the standing approval for the verified number (decisions D2,
    D4: the calling kinds, the wait and the caps, from settings). The owner
    signs it with a passkey in Approvals."""
    number = numbers.active_number(db, principal.user_id)
    if number is None:
        raise _fail(numbers.EmergencyError("no_number"))
    if number.verified_at is None:
        raise _fail(numbers.EmergencyError("not_verified"))
    now = datetime.now(UTC)
    approvals.withdraw_open(db, principal.user_id, principal.actor, ACTION, now)
    rule = StandingCallRule(
        number_id=number.id,
        number_hash=number.number_hash,
        triggers=CALLING_KINDS,
        wait_minutes=settings.emergency_wait_minutes,
        max_per_day=settings.emergency_max_per_day,
        min_gap_minutes=settings.emergency_min_gap_minutes,
        text_id="security_alert_v1",
    )
    row = approvals.propose(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action=ACTION,
        payload=rule.model_dump(mode="json"),
        summary=(
            f"Let the assistant phone your emergency number "
            f"({masked(number.number)}) when a serious security alert goes "
            "unanswered."
        ),
        target=f"emergency_number:{number.id}",
        source_ref=None,
        now=now,
        mode="standing",
        ttl=STANDING_TTL,
    )
    return ProposedOut(approval_id=row.id)


@router.delete("/standing", status_code=status.HTTP_204_NO_CONTENT)
def withdraw(principal: CurrentPrincipal, db: DbSession) -> Response:
    """Withdraw the standing approval now. No passkey: stopping must be easy."""
    approvals.withdraw_open(
        db, principal.user_id, principal.actor, ACTION, datetime.now(UTC)
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
