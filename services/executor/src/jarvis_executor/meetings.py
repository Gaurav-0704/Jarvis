"""Meetings between paired assistants (Phase 10 slice 4d, D8). **Protected path.**

Three once kinds run through :func:`jarvis_executor.run.execute`, which has
already verified the signature, the payload, the DLP filter, the stop
switches, the Google scope and the outbound limits. :func:`check` adds,
in the same locked step, what the meeting row must say:

* ``federation.meeting_request``: the request this approval created, still
  open, starting later. The send holds the times only, checked by the same
  strict parser a receiver applies.
* ``federation.meeting_accept``: a request this owner received from that
  peer, still open, answered within ``REPLY_WITHIN`` of arriving and before
  it starts, at the signed times. The hold goes on the owner's own Jarvis
  calendar first (no attendees, ``sendUpdates=none``; its event id comes
  from the meeting, so a second accept finds the same hold), then the reply.
* ``federation.meeting_decline``: the same checks; the reply only.

The asking owner's hold (:func:`execute_hold`, the ``meeting_hold`` job)
runs after the peer accepted. It re-verifies the asking owner's signed
request the way :mod:`jarvis_executor.run` does (signature over the payload
as stored now, never withdrawn, the stop switches, the scope, the limits)
and that the request names this meeting's peer and times, which start
later. A hold that stopped mid-call is swept as failed and never re-run by
itself. Audit entries hold ids and codes only (rule 5).
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.actions import (
    MeetingAccept,
    MeetingDecline,
    MeetingRequest,
    parse_payload,
)
from jarvis_core.approvals import canonical_payload, payload_hash
from jarvis_core.db.models import (
    Approval,
    AuditLogEntry,
    CalendarEvent,
    Device,
    FederationMeeting,
    GoogleConnection,
    UserSettings,
)
from jarvis_core.federation_meetings import (
    REPLY_WITHIN,
    REQUEST,
    parse_request,
    request_payload,
)
from jarvis_core.google.client import GoogleClient
from jarvis_core.google.connection import CALENDAR_APP, access_token
from jarvis_core.security import monitor
from jarvis_core.settings import Settings
from jarvis_executor import limits
from jarvis_executor.federation_send import FederationSender
from jarvis_executor.google_write import GoogleWriter, WriteError
from jarvis_executor.verify import SignatureError, verify_approval
from jarvis_guardian import egress
from jarvis_guardian.dlp import Ref, redact

ACTOR = "executor"
HOLD = "federation.meeting_hold"  # the audit kind of the asking owner's hold


def _meeting(db: Session, meeting_id: uuid.UUID) -> FederationMeeting | None:
    return db.scalar(
        select(FederationMeeting)
        .where(FederationMeeting.id == meeting_id)
        .with_for_update()
    )


def _same_times(meeting: FederationMeeting, start: datetime, end: datetime) -> bool:
    return meeting.starts_at == start and meeting.ends_at == end


def check(db: Session, typed: BaseModel, row: Approval, at: datetime) -> str | None:
    """A refusal code for a meeting kind whose row doesn't allow it now, or
    ``None``. Called by ``run.prepare`` with the approval row locked."""
    if isinstance(typed, MeetingRequest):
        meeting = db.scalar(
            select(FederationMeeting)
            .where(
                FederationMeeting.owner_id == row.owner_id,
                FederationMeeting.request_approval_id == row.id,
                FederationMeeting.role == "sent",
            )
            .with_for_update()
        )
        if meeting is None:
            return "no_meeting"
        if meeting.peer_id != typed.peer_id or not _same_times(
            meeting, typed.start, typed.end
        ):
            return "invalid_payload"
        if meeting.status != "open":
            return "not_open"
        if meeting.starts_at <= at:
            return "past"
        return None
    if isinstance(typed, (MeetingAccept, MeetingDecline)):
        meeting = _meeting(db, typed.meeting_id)
        if (
            meeting is None
            or meeting.owner_id != row.owner_id
            or meeting.role != "received"
            or meeting.peer_id != typed.peer_id
        ):
            return "no_meeting"
        if isinstance(typed, MeetingAccept) and not _same_times(
            meeting, typed.start, typed.end
        ):
            return "invalid_payload"
        if meeting.status != "open":
            return "not_open"
        if meeting.starts_at <= at:
            return "past"
        if meeting.created_at <= at - REPLY_WITHIN:
            return "too_late"
    return None


def perform(
    factory: sessionmaker[Session],
    settings: Settings,
    approval_id: uuid.UUID,
    owner_id: uuid.UUID,
    typed: MeetingRequest | MeetingAccept | MeetingDecline,
    *,
    writer: GoogleWriter,
    reader: GoogleClient,
    sender: FederationSender | None,
) -> str:
    """Step 2 for the three kinds (no transaction open)."""
    send = sender or FederationSender()
    at = datetime.now(UTC)
    if isinstance(typed, MeetingRequest):
        payload = request_payload(typed.start, typed.end)
        try:
            # Defence in depth: what leaves passes the receiver's own check.
            parse_request(payload, at)
        except ValueError:
            raise WriteError("bad_request") from None
        return send.send_kind(
            factory,
            owner_id,
            typed.peer_id,
            kind="meeting_request",
            payload=payload,
            msg_id=approval_id.hex,
            now=at,
            own_origin=settings.federation_origin,
        )
    with factory() as db:
        meeting = db.get(FederationMeeting, typed.meeting_id)
        if meeting is None or meeting.owner_id != owner_id:
            raise WriteError("no_meeting")
        msg_id = meeting.msg_id
    if isinstance(typed, MeetingAccept):
        event = _write_hold(
            factory, settings, owner_id, typed.meeting_id, typed, writer, reader
        )
        # Recorded at once, in its own transaction (review of slice 4d): if
        # the reply then fails, the hold is still known and the request is
        # no longer answerable.
        with factory() as db, db.begin():
            held = _meeting(db, typed.meeting_id)
            if held is not None and held.owner_id == owner_id:
                held.event_ref = event[:128]
                _add_event(db, owner_id, held, typed.title)
    return send.send_kind(
        factory,
        owner_id,
        typed.peer_id,
        kind="meeting_reply",
        payload={"accepted": isinstance(typed, MeetingAccept)},
        msg_id=msg_id,
        now=at,
        own_origin=settings.federation_origin,
    )


def _write_hold(
    factory: sessionmaker[Session],
    settings: Settings,
    owner_id: uuid.UUID,
    meeting_id: uuid.UUID,
    typed: MeetingRequest | MeetingAccept,
    writer: GoogleWriter,
    reader: GoogleClient,
) -> str:
    """The hold on the owner's own Jarvis calendar: no attendees, no
    invitation (D8). The event id is derived from the meeting, so a second
    try finds the same event."""
    from jarvis_executor.run import calendar_id

    access = access_token(factory, settings, owner_id, reader)
    calendar = calendar_id(factory, owner_id, writer, access.token)
    return writer.create_event(access.token, calendar, meeting_id, typed.hold())


def claim(db: Session, typed: BaseModel, at: datetime) -> None:
    """An accept or decline cleared to run takes the received request, in
    the same locked step (review of slice 4d): a second answer, even one
    already approved, is then refused as ``not_open``."""
    if isinstance(typed, (MeetingAccept, MeetingDecline)):
        meeting = _meeting(db, typed.meeting_id)
        if meeting is not None:
            meeting.status = "answering"
            meeting.started_at = at


def answer_failed(
    db: Session, action: str, payload: dict[str, Any], owner_id: uuid.UUID, code: str
) -> None:
    """An accept or decline that failed in step 2. With no hold written the
    request is open again (the owner may answer again). With a hold written
    but no reply delivered it is ``failed``: the hold stays on the calendar,
    the request can't be declined, and nothing is retried by itself."""
    try:
        typed = parse_payload(action, payload)
    except ValueError:
        return
    if not isinstance(typed, (MeetingAccept, MeetingDecline)):
        return
    meeting = _meeting(db, typed.meeting_id)
    if meeting is None or meeting.owner_id != owner_id:
        return
    if meeting.status != "answering":
        return
    if meeting.event_ref is None:
        meeting.status = "open"
        meeting.started_at = None
    else:
        meeting.status = "failed"
        meeting.reason = code[:64]


def _add_event(
    db: Session, owner_id: uuid.UUID, meeting: FederationMeeting, title: str
) -> None:
    """The hold on the Calendar tab (#365), once per meeting."""
    source_ref = f"federation_meeting:{meeting.id}"
    exists = db.scalar(
        select(CalendarEvent.id).where(
            CalendarEvent.owner_id == owner_id,
            CalendarEvent.source_ref == source_ref,
        )
    )
    if exists is None:
        db.add(
            CalendarEvent(
                owner_id=owner_id,
                title=title,
                starts_at=meeting.starts_at,
                ends_at=meeting.ends_at,
                status="confirmed",
                source_ref=source_ref,
            )
        )


def record(
    db: Session, action: str, payload: dict[str, Any], owner_id: uuid.UUID
) -> None:
    """After an accept or decline ran: the meeting row says so, and an
    accepted meeting's hold shows on the Calendar tab."""
    if action not in ("federation.meeting_accept", "federation.meeting_decline"):
        return
    typed = parse_payload(action, payload)
    if not isinstance(typed, (MeetingAccept, MeetingDecline)):
        return
    meeting = _meeting(db, typed.meeting_id)
    if meeting is None or meeting.owner_id != owner_id:
        return
    meeting.replied_at = datetime.now(UTC)
    meeting.reason = None
    if isinstance(typed, MeetingAccept):
        meeting.status = "held"
        meeting.event_ref = meeting.event_ref or meeting.id.hex
        _add_event(db, owner_id, meeting, typed.title)
    else:
        meeting.status = "declined"


# The asking owner's hold, after the peer accepted.


@dataclass(frozen=True)
class HoldPlan:
    """What step 1 cleared to write."""

    meeting_id: uuid.UUID
    owner_id: uuid.UUID
    approval_id: uuid.UUID
    request: MeetingRequest


def _audit(
    db: Session,
    meeting: FederationMeeting,
    action: str,
    at: datetime,
    **details: object,
) -> None:
    target = (
        Ref.of("approval", meeting.request_approval_id)
        if meeting.request_approval_id
        else Ref.of("federation_meeting", meeting.id)
    )
    audit.append(
        db,
        owner_id=meeting.owner_id,
        actor=ACTOR,
        action=action,
        target=target,
        details={
            "kind": HOLD,
            "meeting": Ref.of("federation_meeting", meeting.id),
            **details,
        },
        now=at,
    )


def _refuse(db: Session, meeting: FederationMeeting, code: str, at: datetime) -> str:
    meeting.status = "failed"
    meeting.reason = code
    _audit(db, meeting, "execute.refused", at, reason=code)
    return f"refused:{code}"


def _withdrawn(db: Session, owner_id: uuid.UUID, approval_id: uuid.UUID) -> bool:
    """Whether a trusted ``approval.withdrawn`` entry names this approval."""
    rows = db.scalars(
        select(AuditLogEntry).where(
            AuditLogEntry.owner_id == owner_id,
            AuditLogEntry.action == "approval.withdrawn",
            AuditLogEntry.target == Ref.of("approval", approval_id),
        )
    ).all()
    keys = audit.keys()
    return any(monitor.trusted(r, keys) for r in rows)


def prepare_hold(
    db: Session, settings: Settings, meeting_id: uuid.UUID, at: datetime
) -> HoldPlan | str:
    """Step 1 of the asking owner's hold (see the module docstring)."""
    meeting = _meeting(db, meeting_id)
    if meeting is None:
        return "missing"
    if meeting.role != "sent" or meeting.status != "accepted":
        return f"already:{meeting.status}"
    request = (
        db.scalar(
            select(Approval)
            .where(Approval.id == meeting.request_approval_id)
            .with_for_update()
        )
        if meeting.request_approval_id
        else None
    )
    if (
        request is None
        or request.owner_id != meeting.owner_id
        or request.action != REQUEST
    ):
        return _refuse(db, meeting, "no_request", at)
    if request.status != "approved" or _withdrawn(db, meeting.owner_id, request.id):
        return _refuse(db, meeting, "not_approved", at)
    if request.exec_status not in ("executing", "executed"):
        return _refuse(db, meeting, "not_sent", at)
    if meeting.starts_at <= at:
        return _refuse(db, meeting, "past", at)
    flags = db.scalar(
        select(UserSettings).where(UserSettings.owner_id == meeting.owner_id)
    )
    if flags is None or flags.outbound_stopped:
        return _refuse(db, meeting, "outbound_stopped", at)
    if flags.kill_switch:
        return _refuse(db, meeting, "kill_switch", at)
    device = db.get(Device, request.device_id) if request.device_id else None
    try:
        verify_approval(
            request, device, rp_id=settings.rp_id, origins=settings.allowed_origins
        )
    except SignatureError as exc:
        return _refuse(db, meeting, exc.code, at)
    if request.payload is None or payload_hash(request.payload) != request.payload_hash:
        return _refuse(db, meeting, "payload_changed", at)
    try:
        typed = parse_payload(REQUEST, json.loads(request.payload))
    except ValueError:
        return _refuse(db, meeting, "invalid_payload", at)
    if (
        not isinstance(typed, MeetingRequest)
        or canonical_payload(typed.model_dump(mode="json")) != request.payload
        or typed.peer_id != meeting.peer_id
        or not _same_times(meeting, typed.start, typed.end)
    ):
        return _refuse(db, meeting, "invalid_payload", at)
    if redact(typed.title, recheck=True).findings:
        return _refuse(db, meeting, "dlp_finding", at)
    conn = db.scalar(
        select(GoogleConnection).where(GoogleConnection.owner_id == meeting.owner_id)
    )
    if conn is None or conn.status != "active":
        return _refuse(db, meeting, "not_connected", at)
    if CALENDAR_APP not in conn.scope.split():
        return _refuse(db, meeting, "scope_missing", at)
    limits.lock_owner(db, meeting.owner_id)
    code = limits.check_and_record(
        db,
        owner_id=meeting.owner_id,
        kind=HOLD,
        recipients=[],
        approval_id=request.id,
        now=at,
    )
    if code is not None:
        return _refuse(db, meeting, code, at)
    meeting.status = "holding"
    meeting.started_at = at
    _audit(db, meeting, "execute.started", at)
    return HoldPlan(meeting.id, meeting.owner_id, request.id, typed)


def execute_hold(
    factory: sessionmaker[Session],
    settings: Settings,
    meeting_id: uuid.UUID,
    *,
    writer: GoogleWriter | None = None,
    reader: GoogleClient | None = None,
    now: Any = lambda: datetime.now(UTC),
) -> str:
    """Make the asking owner's hold for an accepted meeting. Returns an
    outcome code for the job."""
    with factory() as db, db.begin():
        plan = prepare_hold(db, settings, meeting_id, now())
    if not isinstance(plan, HoldPlan):
        return plan
    try:
        with egress.acting_for(plan.owner_id):
            event = _write_hold(
                factory,
                settings,
                plan.owner_id,
                plan.meeting_id,
                plan.request,
                writer or GoogleWriter(),
                reader or GoogleClient(),
            )
    except Exception as exc:
        code = (exc.code if isinstance(exc, WriteError) else type(exc).__name__)[:64]
        with factory() as db, db.begin():
            meeting = _meeting(db, plan.meeting_id)
            if meeting is not None and meeting.status == "holding":
                meeting.status = "failed"
                meeting.reason = code
                _audit(db, meeting, "execute.failed", now(), error=code)
        return f"failed:{code[:40]}"
    with factory() as db, db.begin():
        meeting = _meeting(db, plan.meeting_id)
        if meeting is None:
            # Unpaired meanwhile (the row went with the peer, D10): Google
            # has the hold all the same, so it is recorded (review of 4d).
            db.add(
                CalendarEvent(
                    owner_id=plan.owner_id,
                    title=plan.request.title,
                    starts_at=plan.request.start,
                    ends_at=plan.request.end,
                    status="confirmed",
                    source_ref=f"federation_meeting:{plan.meeting_id}",
                )
            )
            audit.append(
                db,
                owner_id=plan.owner_id,
                actor=ACTOR,
                action="execute.done_late",
                target=Ref.of("approval", plan.approval_id),
                details={
                    "kind": HOLD,
                    "meeting": Ref.of("federation_meeting", plan.meeting_id),
                    "status": "missing",
                },
                now=now(),
            )
            return "late:missing"
        late = meeting.status != "holding"
        if not late:
            meeting.status = "held"
            meeting.event_ref = event[:128]
        # Google has it either way, so the Calendar tab shows it.
        _add_event(db, plan.owner_id, meeting, plan.request.title)
        _audit(
            db,
            meeting,
            "execute.done_late" if late else "execute.done",
            now(),
            **({"status": meeting.status} if late else {}),
        )
    return f"late:{meeting.status}" if late else "held"


def sweep_holds(
    factory: sessionmaker[Session], *, older_than: timedelta, now: datetime
) -> int:
    """Holds and answers stopped mid-call: marked failed (``interrupted``),
    never re-run by themselves."""
    with factory() as db, db.begin():
        stuck = db.scalars(
            select(FederationMeeting)
            .where(
                FederationMeeting.status.in_(("holding", "answering")),
                FederationMeeting.started_at < now - older_than,
            )
            .with_for_update(skip_locked=True)
        ).all()
        for meeting in stuck:
            meeting.status = "failed"
            meeting.reason = "interrupted"
            _audit(db, meeting, "execute.failed", now, error="interrupted")
        return len(stuck)
