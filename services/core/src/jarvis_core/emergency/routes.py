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
* ``POST /emergency/test-call``: propose one test call (step-up; one an
  hour), which the owner approves with a passkey like any call (#221).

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
from jarvis_core.db.models import Approval, EmergencyCall, User
from jarvis_core.emergency import numbers
from jarvis_core.settings import Settings

router = APIRouter(
    prefix="/emergency", tags=["emergency"], dependencies=[Depends(require_principal)]
)
ACTION = "call.owner_emergency"
VERIFY = "call.owner_verify"
TEST = "call.owner_test"
STANDING_TTL = timedelta(days=365)
TEST_EVERY = timedelta(hours=1)
TEST_TTL = timedelta(minutes=15)
_ERRORS = {
    "bad_number": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "no_number": status.HTTP_409_CONFLICT,
    "not_verified": status.HTTP_409_CONFLICT,
    "no_code": status.HTTP_409_CONFLICT,
    "wrong_code": status.HTTP_400_BAD_REQUEST,
    "too_soon": status.HTTP_429_TOO_MANY_REQUESTS,
    "calls_disabled": status.HTTP_409_CONFLICT,
}


def _calls_on(settings: Settings) -> None:
    """Phone calls are off unless the operator turned them on (owner
    decision 2026-12-06): nothing that leads to a call is proposed."""
    if not settings.emergency_calls_enabled:
        raise _fail(numbers.EmergencyError("calls_disabled"))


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
    verify_approval_id: uuid.UUID | None  # a verification call waiting for approval
    test_approval_id: uuid.UUID | None  # a test call waiting for approval
    test_available_at: datetime | None  # None: a test call may be asked for now
    provider_configured: bool
    calls_enabled: bool  # phone calls turned on (off by default, 2026-12-06)
    calls: list[CallOut]


def _latest(db: DbSession, owner_id: uuid.UUID, action: str) -> Approval | None:
    return db.scalar(
        select(Approval)
        .where(Approval.owner_id == owner_id, Approval.action == action)
        .order_by(Approval.created_at.desc())
        .limit(1)
    )


def _waiting(row: Approval | None, now: datetime) -> Approval | None:
    """``row`` if it still waits for the owner's approval (pending and not
    expired), else None."""
    if row is None or row.status != "pending":
        return None
    if row.expires_at is not None and row.expires_at <= now:
        return None
    return row


def _next_test(db: DbSession, owner_id: uuid.UUID, now: datetime) -> datetime | None:
    """When the next test call may be asked for: an hour after the last one
    was asked for (approved or not), or None if it may be now."""
    last = _latest(db, owner_id, TEST)
    if last is None or last.created_at + TEST_EVERY <= now:
        return None
    return last.created_at + TEST_EVERY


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
    now = datetime.now(UTC)
    verify = _waiting(_latest(db, principal.user_id, VERIFY), now)
    test = _waiting(_latest(db, principal.user_id, TEST), now)
    available = _next_test(db, principal.user_id, now)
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
        verify_approval_id=verify.id if verify is not None else None,
        test_approval_id=test.id if test is not None else None,
        test_available_at=available,
        provider_configured=settings.telephony_provider is not None,
        calls_enabled=settings.emergency_calls_enabled,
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
    _calls_on(settings)
    require_recent_auth(settings, principal)
    now = datetime.now(UTC)
    # The old number's standing approval and any pending verification call.
    approvals.withdraw_open(db, principal.user_id, principal.actor, ACTION, now)
    approvals.withdraw_open(db, principal.user_id, principal.actor, VERIFY, now)
    approvals.withdraw_open(db, principal.user_id, principal.actor, TEST, now)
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
        action=VERIFY,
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
    _calls_on(settings)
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


@router.post("/test-call")
def propose_test_call(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> ProposedOut:
    """Ask for one test call to the verified number (#221): step-up, at most
    one an hour. The owner then approves it with a passkey; the executor
    places it with the fixed test words."""
    _calls_on(settings)
    require_recent_auth(settings, principal)
    number = numbers.active_number(db, principal.user_id)
    if number is None:
        raise _fail(numbers.EmergencyError("no_number"))
    if number.verified_at is None:
        raise _fail(numbers.EmergencyError("not_verified"))
    # One owner's requests one at a time, so two can't both pass the check.
    db.execute(select(User.id).where(User.id == principal.user_id).with_for_update())
    now = datetime.now(UTC)
    if _next_test(db, principal.user_id, now) is not None:
        raise _fail(numbers.EmergencyError("too_soon"))
    row = approvals.propose(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action=TEST,
        payload={"number_id": str(number.id)},
        summary=f"One test call to your emergency number ({masked(number.number)}).",
        target=f"emergency_number:{number.id}",
        source_ref=None,
        now=now,
        ttl=TEST_TTL,
    )
    return ProposedOut(approval_id=row.id)
