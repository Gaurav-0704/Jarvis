"""Place one emergency call to the owner (Phase 8, ADR 0038). **Protected
path.**

The escalation job queues an ``emergency_calls`` row; this is the only code
that turns it into a call. Like :mod:`jarvis_executor.run`:

1. One locked transaction, no network. The standing approval must be:

   * the owner's, ``approved``, mode ``standing``, ``call.owner_emergency``,
     unexpired;
   * signed by the owner's passkey over the rule exactly as stored now (a
     revoked device, an edited rule or a forged signature fail).

   The number must be the one the rule names (id and keyed hash), the
   owner's, verified and not revoked. Stop-all outbound must be off. The
   kill switch does **not** stop this kind (decision D8). The rule's caps
   allow it (dial attempts a day, the gap between them), and the outbound rate
   limits allow it (#70, recorded in the same step). The finding the call
   was queued for is re-checked (trusted, unacknowledged, under a day old),
   and a trusted ``approval.withdrawn`` entry refuses for good. Then
   ``calling`` and ``execute.started`` are committed.
2. The call, with no transaction open, saying the rule's fixed text.
3. ``placed`` (with the provider's id) or ``failed``, and its audit entry.

A refusal is recorded (``refused``, a reason code, ``execute.refused``) and
never retried by itself. The executor writes its own audit entries (rule 5):
ids and codes only, never the number.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.actions import SPOKEN_TEXT, StandingCallRule, parse_payload
from jarvis_core.approvals import canonical_payload, payload_hash
from jarvis_core.db.models import (
    Approval,
    AuditLogEntry,
    Device,
    EmergencyCall,
    EmergencyNumber,
    UserSettings,
)
from jarvis_core.db.sealed import name_hashes
from jarvis_core.security import monitor, report
from jarvis_core.settings import Settings
from jarvis_executor import limits
from jarvis_executor.telephony import Telephony, TelephonyError, from_settings
from jarvis_executor.verify import SignatureError, verify_approval
from jarvis_guardian import egress
from jarvis_guardian.dlp import Ref

ACTOR = "executor"
ACTION = "call.owner_emergency"
DAY = timedelta(days=1)
BLOCKED = "emergency.call.blocked"
# Refusals only the owner can fix (re-sign, re-verify): each also writes
# ``emergency.call.blocked``, which the Guardian turns into a finding and a
# push, so a broken alarm is never silent. Expected stops (stop-all, a
# withdrawal, the caps, an answered alert) don't.
NEEDS_OWNER = frozenset(
    {
        "not_standing",
        "expired",
        "payload_changed",
        "invalid_payload",
        "wrong_number",
        "unverified_number",
        "not_run",
        # The signature checks (verify.SignatureError codes).
        "malformed_assertion",
        "no_signature",
        "device_revoked",
        "wrong_device",
        "wrong_type",
        "bad_nonce",
        "wrong_origin",
        "wrong_rp",
        "not_user_verified",
        "bad_signature",
    }
)
QUEUED_STALE = timedelta(hours=2)  # past every job retry and lease
MAX_AGE = timedelta(hours=24)  # as the escalation job


@dataclass(frozen=True)
class CallPlan:
    """What step 1 cleared: who, which number, which words."""

    call_id: uuid.UUID
    owner_id: uuid.UUID
    approval_id: uuid.UUID
    to: str
    text: str


def _audit(
    db: Session, call: EmergencyCall, action: str, at: datetime, **details: object
) -> None:
    audit.append(
        db,
        owner_id=call.owner_id,
        actor=ACTOR,
        action=action,
        target=Ref.of("approval", call.approval_id),
        details={
            "kind": ACTION,
            "call": Ref.of("emergency_call", call.id),
            **details,
        },
        now=at,
    )


def _blocked(db: Session, call: EmergencyCall, code: str, at: datetime) -> None:
    if code in NEEDS_OWNER:
        _audit(db, call, BLOCKED, at, reason=code)


def _refuse(db: Session, call: EmergencyCall, code: str, at: datetime) -> str:
    call.status = "refused"
    call.reason = code
    _audit(db, call, "execute.refused", at, reason=code)
    _blocked(db, call, code, at)
    return f"refused:{code}"


def _caps(
    db: Session, call: EmergencyCall, rule: StandingCallRule, at: datetime
) -> str | None:
    # Every dial attempt counts: one in flight, placed, or failed after the
    # provider may have rung (a failure is not proof it didn't).
    started = db.scalars(
        select(EmergencyCall.started_at).where(
            EmergencyCall.owner_id == call.owner_id,
            EmergencyCall.status.in_(("calling", "placed", "failed")),
            EmergencyCall.started_at > at - DAY,
        )
    ).all()
    if len(started) >= rule.max_per_day:
        return "cap_per_day"
    newest = max((t for t in started if t is not None), default=None)
    if newest is not None and at - newest < timedelta(minutes=rule.min_gap_minutes):
        return "cap_gap"
    return None


def _withdrawn(db: Session, call: EmergencyCall) -> bool:
    """Whether a trusted ``approval.withdrawn`` entry names this approval:
    a withdrawal stays final even if the row's status is flipped back."""
    rows = db.scalars(
        select(AuditLogEntry).where(
            AuditLogEntry.owner_id == call.owner_id,
            AuditLogEntry.action == "approval.withdrawn",
            AuditLogEntry.target == Ref.of("approval", call.approval_id),
        )
    ).all()
    keys = audit.keys()
    return any(monitor.trusted(r, keys) for r in rows)


def _finding_refusal(
    db: Session, call: EmergencyCall, rule: StandingCallRule, at: datetime
) -> str | None:
    """Re-check, at dial time, the finding the call was queued for: still a
    trusted finding of a kind the rule names, not acknowledged since, and
    less than a day old. A call row written without the escalation job (no
    finding, or a forged one) doesn't dial."""
    if call.finding_seq is None:
        return "no_finding"
    match = [
        f for f in report.findings(db, call.owner_id, at) if f.seq == call.finding_seq
    ]
    if not match or match[0].kind not in rule.triggers:
        return "no_finding"
    if match[0].acknowledged:
        return "acknowledged"
    if at - match[0].ts > MAX_AGE:
        return "finding_too_old"
    return None


def prepare(
    db: Session, settings: Settings, call_id: uuid.UUID, at: datetime
) -> CallPlan | str:
    """Step 1 (see the module docstring)."""
    call = db.scalar(
        select(EmergencyCall).where(EmergencyCall.id == call_id).with_for_update()
    )
    if call is None:
        return "missing"
    if call.status != "queued":
        return f"already:{call.status}"
    if not settings.emergency_calls_enabled:
        # Calls are off unless the operator turned them on (owner decision
        # 2026-12-06): the alarm is repeated pushes. An expected stop, not a
        # broken alarm, so no emergency.call.blocked.
        return _refuse(db, call, "calls_disabled", at)
    row = db.scalar(
        select(Approval).where(Approval.id == call.approval_id).with_for_update()
    )
    if (
        row is None
        or row.owner_id != call.owner_id
        or row.mode != "standing"
        or row.action != ACTION
    ):
        return _refuse(db, call, "not_standing", at)
    if row.status != "approved" or _withdrawn(db, call):
        return _refuse(db, call, "not_approved", at)
    if row.expires_at is not None and row.expires_at <= at:
        return _refuse(db, call, "expired", at)
    flags = db.scalar(
        select(UserSettings).where(UserSettings.owner_id == call.owner_id)
    )
    if flags is None or flags.outbound_stopped:
        return _refuse(db, call, "outbound_stopped", at)
    # The kill switch is deliberately not checked here (decision D8).
    device = db.get(Device, row.device_id) if row.device_id else None
    try:
        verify_approval(
            row, device, rp_id=settings.rp_id, origins=settings.allowed_origins
        )
    except SignatureError as exc:
        return _refuse(db, call, exc.code, at)
    if row.payload is None or payload_hash(row.payload) != row.payload_hash:
        return _refuse(db, call, "payload_changed", at)
    try:
        rule = parse_payload(ACTION, json.loads(row.payload))
    except ValueError:
        return _refuse(db, call, "invalid_payload", at)
    if (
        not isinstance(rule, StandingCallRule)
        or canonical_payload(rule.model_dump(mode="json")) != row.payload
    ):
        return _refuse(db, call, "invalid_payload", at)
    number = db.get(EmergencyNumber, rule.number_id)
    if (
        number is None
        or number.owner_id != call.owner_id
        or number.id != call.number_id
        or number.revoked_at is not None
    ):
        return _refuse(db, call, "wrong_number", at)
    if number.verified_at is None:
        return _refuse(db, call, "unverified_number", at)
    # Any key in the name-hash ring matches, so a key rotation in progress
    # doesn't stop the alarm; once the signing key is gone it refuses, and
    # the owner is told to sign again (NEEDS_OWNER).
    if not (
        number.number_hash == rule.number_hash
        and rule.number_hash in name_hashes(call.owner_id, number.number)
    ):
        return _refuse(db, call, "wrong_number", at)
    stale = _finding_refusal(db, call, rule, at)
    if stale is not None:
        return _refuse(db, call, stale, at)
    # One owner's calls are checked one at a time: the caps count rows that
    # a concurrent call would otherwise add after this read.
    limits.lock_owner(db, call.owner_id)
    capped = _caps(db, call, rule, at)
    if capped is not None:
        return _refuse(db, call, capped, at)
    code = limits.check_and_record(
        db,
        owner_id=call.owner_id,
        kind=ACTION,
        recipients=[f"number:{number.id}"],
        approval_id=row.id,
        now=at,
    )
    if code is not None:
        return _refuse(db, call, code, at)
    call.status = "calling"
    call.started_at = at
    _audit(db, call, "execute.started", at)
    return CallPlan(
        call.id, call.owner_id, row.id, number.number, SPOKEN_TEXT[rule.text_id]
    )


def execute_alarm(
    factory: sessionmaker[Session],
    settings: Settings,
    call_id: uuid.UUID,
    *,
    telephony: Telephony | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """Place one queued emergency call. Returns an outcome code for the job."""
    with factory() as db, db.begin():
        plan = prepare(db, settings, call_id, now())
    if not isinstance(plan, CallPlan):
        return plan
    failed: str | None = None
    ref = ""
    try:
        provider = telephony or from_settings(settings)
        with egress.acting_for(plan.owner_id):
            ref = provider.place_call(plan.to, plan.text)
    except TelephonyError as exc:
        failed = exc.code
    except Exception as exc:  # unexpected: recorded as a failure, never retried
        failed = type(exc).__name__
    with factory() as db, db.begin():
        call = db.get(EmergencyCall, plan.call_id, with_for_update=True)
        if call is None:
            return "missing"
        at = now()
        if call.status != "calling":
            # Swept as interrupted while the provider was answering: keep
            # that outcome, record what actually happened next to it.
            _audit(
                db,
                call,
                "execute.done_late",
                at,
                outcome="failed" if failed is not None else "placed",
            )
            return f"late:{call.status}"
        if failed is not None:
            call.status = "failed"
            call.reason = failed[:64]
            _audit(db, call, "execute.failed", at, error=failed[:64])
            return f"failed:{failed[:40]}"
        call.status = "placed"
        call.placed_at = at
        call.provider_ref = ref[:64]
        _audit(db, call, "execute.done", at)
    return "placed"


def sweep_calls(
    factory: sessionmaker[Session],
    *,
    older_than: timedelta,
    now: datetime,
    queued_after: timedelta = QUEUED_STALE,
) -> int:
    """A call stuck in ``calling`` (its job's lease lapsed) becomes ``failed``
    (``interrupted``), audited, and is never placed again by itself: whether
    the provider dialled is unknown. A call still ``queued`` after
    ``queued_after`` (its job died or never ran) becomes ``failed``
    (``not_run``), audited, and the owner is told (``emergency.call.blocked``):
    its finding is never lost silently. Returns how many."""
    swept = 0
    with factory() as db, db.begin():
        stale = db.scalars(
            select(EmergencyCall)
            .where(
                EmergencyCall.status == "queued",
                EmergencyCall.created_at < now - queued_after,
            )
            .with_for_update(skip_locked=True)
        ).all()
        for call in stale:
            call.status = "failed"
            call.reason = "not_run"
            _audit(db, call, "execute.failed", now, error="not_run", swept=True)
            _blocked(db, call, "not_run", now)
            swept += 1
        rows = db.scalars(
            select(EmergencyCall)
            .where(
                EmergencyCall.status == "calling",
                EmergencyCall.started_at < now - older_than,
            )
            .with_for_update(skip_locked=True)
        ).all()
        for call in rows:
            call.status = "failed"
            call.reason = "interrupted"
            _audit(db, call, "execute.failed", now, error="interrupted", swept=True)
            swept += 1
    return swept
