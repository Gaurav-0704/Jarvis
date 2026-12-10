"""Run one approved action (ADR 0022 D3, D4). **Protected path.**

1. One locked transaction, no network: the approval is the owner's,
   ``approved``, unexpired and not already done; its stored passkey
   signature verifies against the payload as stored now (a revoked device
   fails); stop-all outbound is off (every kind); the kill switch is off
   (except ``owner_alarm`` kinds, Phase 8 D8); the payload is still valid
   and the DLP filter finds nothing; the Google connection grants the
   kind's scope; the rate limits allow it (#70; the action is recorded in the
   ledger in this same step, before any call). Then
   ``exec_status = executing`` and ``execute.started`` are committed.
2. The outbound call, with no transaction open: Google, or the pages of a
   ``web.fetch`` (ADR 0028), which needs no Google connection.
3. ``executed`` (with Google's id) or ``failed`` and its audit entry.

A refusal is recorded (``exec_status = refused``, a reason code, an
``execute.refused`` entry) and never retried by itself. A run that stopped
after step 1 (crash, lost lease) is marked ``failed`` with ``interrupted``
and never re-run by itself (ADR 0022 D4); the owner proposes again. The
writes are idempotent anyway (event id, draft Message-ID) as a second line.
The executor writes its own audit entries (rule 5): ids and codes only.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.actions import (
    KINDS,
    SPOKEN_TEXT,
    CalendarEventDraft,
    EmailDraft,
    FederationAccept,
    FederationKeyRotation,
    FederationMessage,
    FederationPair,
    FederationUnpairNotice,
    FreeBusyQuery,
    GitHubIssue,
    ListApply,
    ListChange,
    MeetingAccept,
    MeetingDecline,
    MeetingRequest,
    OwnerTestCall,
    OwnerVerifyCall,
    WebFetch,
    parse_payload,
)
from jarvis_core.approvals import DLP_EXEMPT_KEYS, canonical_payload, payload_hash
from jarvis_core.db.models import (
    Approval,
    CalendarEvent,
    Device,
    EmergencyNumber,
    FederationPeer,
    GoogleConnection,
    UserSettings,
)
from jarvis_core.emergency.numbers import new_code, spoken_code
from jarvis_core.google.client import GoogleClient
from jarvis_core.google.connection import access_token, lock_connection
from jarvis_core.orchestrator import assistant_name
from jarvis_core.settings import Settings
from jarvis_executor import federation_send, limits, lists, meetings
from jarvis_executor.federation_send import FederationSender
from jarvis_executor.github_write import GitHubWriter
from jarvis_executor.google_write import GoogleWriter, WriteError
from jarvis_executor.telephony import Telephony, TelephonyError, from_settings
from jarvis_executor.verify import SignatureError, verify_approval
from jarvis_executor.web_fetch import PageFetcher, fetch_pages
from jarvis_guardian import egress
from jarvis_guardian.dlp import Ref, redact

logger = logging.getLogger(__name__)
ACTOR = "executor"


@dataclass(frozen=True)
class Plan:
    """What step 1 cleared to run."""

    approval_id: uuid.UUID
    owner_id: uuid.UUID
    action: str
    payload: dict[str, Any]


def _refuse(db: Session, row: Approval, code: str, at: datetime) -> str:
    row.exec_status = "refused"
    row.exec_error = code
    audit.append(
        db,
        owner_id=row.owner_id,
        actor=ACTOR,
        action="execute.refused",
        target=Ref.of("approval", row.id),
        details={"reason": code, "kind": row.action},
        now=at,
    )
    return f"refused:{code}"


def _dlp_findings(payload: dict[str, Any]) -> list[str]:
    """DLP kinds found in ``payload``: every string at any depth, except the
    string values of top-level exempt id keys (the proposal pass's own set).

    Every string is the output of the proposal's DLP pass
    (approvals._redact_strings, recursive since #471), so it is rechecked as
    such (#458): a link around a marker from that pass isn't read as a new
    password. Anything else found is refused, never redacted."""
    found: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, str):
            found.extend(f.kind for f in redact(value, recheck=True).findings)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)

    for key, value in payload.items():
        if key in DLP_EXEMPT_KEYS and isinstance(value, str):
            continue
        walk(value)
    return found


def _owner_flags(db: Session, owner_id: uuid.UUID) -> tuple[bool, bool]:
    """(outbound stopped, kill switch on). A missing row is both on (fail
    closed)."""
    row = db.scalar(select(UserSettings).where(UserSettings.owner_id == owner_id))
    if row is None:
        return True, True
    return bool(row.outbound_stopped), bool(row.kill_switch)


def prepare(
    db: Session, settings: Settings, approval_id: uuid.UUID, at: datetime
) -> Plan | str:
    """Step 1. Returns the plan, or an outcome code when nothing should run.
    Commits the refusal or the ``executing`` mark with the caller's
    transaction."""
    row = db.scalar(
        select(Approval).where(Approval.id == approval_id).with_for_update()
    )
    if row is None:
        return "missing"
    if row.exec_status in ("executed", "refused", "failed"):
        return f"already:{row.exec_status}"
    if row.exec_status == "executing":
        # A run that stopped mid-call (crash, lost lease) is never run again
        # by itself (ADR 0022 D4): whether Google acted is unknown, and a
        # second call could create a second draft. The owner decides.
        row.exec_status = "failed"
        row.exec_error = "interrupted"
        audit.append(
            db,
            owner_id=row.owner_id,
            actor=ACTOR,
            action="execute.failed",
            target=Ref.of("approval", row.id),
            details={"error": "interrupted", "kind": row.action},
            now=at,
        )
        return "failed:interrupted"
    if row.status != "approved":
        return _refuse(db, row, "not_approved", at)
    kind = KINDS.get(row.action)
    if kind is None:
        return _refuse(db, row, "unknown_kind", at)
    if row.expires_at is not None and row.expires_at <= at:
        return _refuse(db, row, "expired", at)
    stopped, killed = _owner_flags(db, row.owner_id)
    if stopped:
        return _refuse(db, row, "outbound_stopped", at)
    if killed and not kind.owner_alarm:
        return _refuse(db, row, "kill_switch", at)
    device = db.get(Device, row.device_id) if row.device_id else None
    try:
        verify_approval(
            row, device, rp_id=settings.rp_id, origins=settings.allowed_origins
        )
    except SignatureError as exc:
        return _refuse(db, row, exc.code, at)
    if row.payload is None or payload_hash(row.payload) != row.payload_hash:
        return _refuse(db, row, "payload_changed", at)
    try:
        payload = json.loads(row.payload)
        typed = parse_payload(row.action, payload)
    except ValueError:
        return _refuse(db, row, "invalid_payload", at)
    if canonical_payload(typed.model_dump(mode="json")) != row.payload:
        return _refuse(db, row, "invalid_payload", at)
    if _dlp_findings(payload):
        return _refuse(db, row, "dlp_finding", at)
    if (
        isinstance(typed, (OwnerVerifyCall, OwnerTestCall))
        and not settings.emergency_calls_enabled
    ):
        return _refuse(db, row, "calls_disabled", at)  # off by default (2026-12-06)
    if isinstance(typed, GitHubIssue):
        # ADR 0040: only the instance's configured repository, and only with
        # a token in config. A repository changed since approval is refused.
        if settings.github_token is None or settings.engineering_repo is None:
            return _refuse(db, row, "not_configured", at)
        if typed.repo != settings.engineering_repo:
            return _refuse(db, row, "repo_changed", at)
        if settings.engineering_operator_id != row.owner_id:
            # A card approved before the operator changed can't file (D1).
            return _refuse(db, row, "not_operator", at)
    if isinstance(typed, OwnerTestCall):
        # #221: refused here, before execute.started, not after; the call
        # step checks again (the number may change in between).
        number = db.get(EmergencyNumber, typed.number_id)
        if (
            number is None
            or number.owner_id != row.owner_id
            or number.revoked_at is not None
        ):
            return _refuse(db, row, "number_gone", at)
        if number.verified_at is None:
            return _refuse(db, row, "unverified_number", at)
    if (
        isinstance(
            typed,
            (
                FederationMessage,
                FederationPair,
                FederationAccept,
                FederationUnpairNotice,
                FederationKeyRotation,
                FreeBusyQuery,
                MeetingRequest,
                MeetingAccept,
                MeetingDecline,
                ListChange,
            ),
        )
        # Applying a change already received is a local write (review of 4e).
        and not isinstance(typed, ListApply)
        and settings.federation_origin is None
    ):
        # Review of #323: without its own origin the own-tailnet guard can't
        # run, so nothing federated is sent. Refused here, before
        # execute.started charges the outbound limits; the send step checks
        # again.
        return _refuse(db, row, "federation_off", at)
    if isinstance(typed, FederationAccept):
        peer = db.get(FederationPeer, typed.peer_id)
        if (
            peer is None
            or peer.owner_id != row.owner_id
            or peer.status != "pending"
            or peer.role != "inviter"
            or peer.n_b is None
            or peer.expires_at is None
            or peer.expires_at <= at
        ):
            return _refuse(db, row, "no_pairing", at)
    if isinstance(typed, FederationUnpairNotice):
        peer = db.get(FederationPeer, typed.peer_id)
        if peer is None or peer.owner_id != row.owner_id or peer.status != "active":
            return _refuse(db, row, "no_peer", at)
    if isinstance(
        typed,
        (
            FederationMessage,
            FreeBusyQuery,
            MeetingRequest,
            MeetingAccept,
            MeetingDecline,
            ListChange,  # and ListApply
        ),
    ):
        # Phase 10 (review of slice 2): another owner's peer, or one no
        # longer active, is refused here, before execute.started and before
        # the outbound limits are charged. The send step checks again.
        peer = db.get(FederationPeer, typed.peer_id)
        if peer is None or peer.owner_id != row.owner_id or peer.status != "active":
            return _refuse(db, row, "no_peer", at)
    if isinstance(typed, (MeetingRequest, MeetingAccept, MeetingDecline)):
        # Slice 4d: the meeting row must still allow it (open, in time, at
        # the signed times).
        refusal = meetings.check(db, typed, row, at)
        if refusal is not None:
            return _refuse(db, row, refusal, at)
    if isinstance(typed, ListChange):
        # Slice 4e: the peer at Partner here, the list or the change as signed.
        refusal = lists.check(db, typed, row.owner_id)
        if refusal is not None:
            return _refuse(db, row, refusal, at)
    if kind.scope is not None:  # a Google write: the grant must allow it
        conn = db.scalar(
            select(GoogleConnection).where(GoogleConnection.owner_id == row.owner_id)
        )
        if conn is None or conn.status != "active":
            return _refuse(db, row, "not_connected", at)
        if kind.scope not in conn.scope.split():
            return _refuse(db, row, "scope_missing", at)
    if row.mode == "standing":
        # A standing approval runs nothing by itself; each emergency call is
        # checked against it by alarm.execute_alarm (ADR 0038).
        return _refuse(db, row, "standing", at)
    limits.lock_owner(db, row.owner_id)
    code = limits.check_and_record(
        db,
        owner_id=row.owner_id,
        kind=row.action,
        recipients=kind.recipients(typed),
        approval_id=row.id,
        now=at,
    )
    if code is not None:
        return _refuse(db, row, code, at)
    meetings.claim(db, typed, at)  # slice 4d: an answer takes the request
    lists.claim(db, typed, row.id, at)  # slice 4e: an apply takes the change
    row.exec_status = "executing"
    row.exec_started_at = at
    audit.append(
        db,
        owner_id=row.owner_id,
        actor=ACTOR,
        action="execute.started",
        target=Ref.of("approval", row.id),
        details={"kind": row.action},
        now=at,
    )
    return Plan(row.id, row.owner_id, row.action, payload)


def calendar_id(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    writer: GoogleWriter,
    token: str,
) -> str:
    with factory() as db, db.begin():
        conn = db.scalar(
            select(GoogleConnection).where(GoogleConnection.owner_id == owner_id)
        )
        if conn is None:
            raise WriteError("not_connected")
        if conn.calendar_id:
            return conn.calendar_id
        name = assistant_name(db, owner_id)
        zone = db.scalar(
            select(UserSettings.time_zone).where(UserSettings.owner_id == owner_id)
        )
    created = writer.create_calendar(token, name=name, time_zone=zone or "UTC")
    with factory() as db, db.begin():
        conn = lock_connection(db, owner_id)
        if conn is None:
            raise WriteError("not_connected")
        if not conn.calendar_id:  # first writer wins
            conn.calendar_id = created
        return conn.calendar_id


def _verify_call(
    factory: sessionmaker[Session],
    plan: Plan,
    typed: OwnerVerifyCall,
    telephony: Telephony,
) -> str:
    """Phase 8 (ADR 0038): call the owner's new number and speak a fresh
    code. The code is made here, at call time, and only its hash is kept:
    it never sits in the approved payload or the audit log."""
    with factory() as db, db.begin():
        number = db.get(EmergencyNumber, typed.number_id, with_for_update=True)
        if (
            number is None
            or number.owner_id != plan.owner_id
            or number.revoked_at is not None
        ):
            raise WriteError("number_gone")
        code = new_code(db, number, datetime.now(UTC))
        to = number.number
    try:
        return telephony.place_call(to, spoken_code(code))
    except TelephonyError as exc:
        raise WriteError(exc.code) from None


def _test_call(
    factory: sessionmaker[Session],
    plan: Plan,
    typed: OwnerTestCall,
    telephony: Telephony,
) -> str:
    """#221: the owner's test call, to their verified number only, saying the
    fixed test words."""
    with factory() as db:
        number = db.get(EmergencyNumber, typed.number_id)
        if (
            number is None
            or number.owner_id != plan.owner_id
            or number.revoked_at is not None
        ):
            raise WriteError("number_gone")
        if number.verified_at is None:
            raise WriteError("unverified_number")
        to = number.number
    try:
        return telephony.place_call(to, SPOKEN_TEXT["test_call_v1"])
    except TelephonyError as exc:
        raise WriteError(exc.code) from None


def _perform(
    factory: sessionmaker[Session],
    settings: Settings,
    plan: Plan,
    writer: GoogleWriter,
    reader: GoogleClient,
    fetcher: PageFetcher,
    telephony: Telephony | None = None,
    sender: FederationSender | None = None,
    github: GitHubWriter | None = None,
) -> str:
    """Step 2: the outbound call (Google, telephony, or the pages of a
    ``web.fetch``). No transaction is open."""
    typed = parse_payload(plan.action, plan.payload)
    if isinstance(
        typed,
        (
            FederationPair,
            FederationAccept,
            FederationUnpairNotice,
            FederationKeyRotation,
        ),
    ):
        client = (sender or FederationSender()).client
        at = datetime.now(UTC)
        if isinstance(typed, FederationPair):
            return federation_send.pair(
                client, factory, plan.owner_id, typed, at, settings.federation_origin
            )
        if isinstance(typed, FederationAccept):
            return federation_send.accept(
                client, factory, plan.owner_id, plan.approval_id, typed, at
            )
        if isinstance(typed, FederationUnpairNotice):
            return federation_send.unpair_notice(
                client, factory, plan.owner_id, plan.approval_id, typed, at
            )
        return federation_send.rotate(
            client, factory, plan.owner_id, plan.approval_id, at
        )
    if isinstance(typed, FederationMessage):
        return (sender or FederationSender()).send_message(
            factory,
            plan.owner_id,
            plan.approval_id,
            typed,
            datetime.now(UTC),
            own_origin=settings.federation_origin,
        )
    if isinstance(typed, FreeBusyQuery):
        # Slice 4c: an empty query; the message id is the approval's, so the
        # peer's answer can only match a query this owner approved.
        return (sender or FederationSender()).send_kind(
            factory,
            plan.owner_id,
            typed.peer_id,
            kind="freebusy_query",
            payload={},
            msg_id=plan.approval_id.hex,
            now=datetime.now(UTC),
            own_origin=settings.federation_origin,
        )
    if isinstance(typed, (MeetingRequest, MeetingAccept, MeetingDecline)):
        return meetings.perform(
            factory,
            settings,
            plan.approval_id,
            plan.owner_id,
            typed,
            writer=writer,
            reader=reader,
            sender=sender,
        )
    if isinstance(typed, ListChange):
        return lists.perform(
            factory,
            settings,
            plan.approval_id,
            plan.owner_id,
            typed,
            sender=sender,
            at=datetime.now(UTC),
        )
    if isinstance(typed, WebFetch):
        return fetch_pages(factory, plan.approval_id, plan.owner_id, typed, fetcher)
    if isinstance(typed, GitHubIssue):
        if settings.github_token is None:
            raise WriteError("not_configured")
        return (github or GitHubWriter()).file_issue(
            settings.github_token.get_secret_value(), plan.approval_id, typed
        )
    if isinstance(typed, (OwnerVerifyCall, OwnerTestCall)):
        try:
            provider = telephony or from_settings(settings)
        except TelephonyError as exc:
            raise WriteError(exc.code) from None
        if isinstance(typed, OwnerTestCall):
            return _test_call(factory, plan, typed, provider)
        return _verify_call(factory, plan, typed, provider)
    access = access_token(factory, settings, plan.owner_id, reader)
    if isinstance(typed, EmailDraft):
        return writer.create_draft(access.token, plan.approval_id, typed)
    if isinstance(typed, CalendarEventDraft):
        calendar = calendar_id(factory, plan.owner_id, writer, access.token)
        return writer.create_event(access.token, calendar, plan.approval_id, typed)
    raise WriteError("unknown_kind")


def execute(
    factory: sessionmaker[Session],
    settings: Settings,
    approval_id: uuid.UUID,
    *,
    writer: GoogleWriter | None = None,
    reader: GoogleClient | None = None,
    fetcher: PageFetcher | None = None,
    telephony: Telephony | None = None,
    sender: FederationSender | None = None,
    github: GitHubWriter | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """Run one approved action. Returns an outcome code for the job."""
    with factory() as db, db.begin():
        plan = prepare(db, settings, approval_id, now())
    if not isinstance(plan, Plan):
        return plan
    try:
        with egress.acting_for(plan.owner_id):
            object_id = _perform(
                factory,
                settings,
                plan,
                writer or GoogleWriter(),
                reader or GoogleClient(),
                fetcher or PageFetcher(),
                telephony,
                sender,
                github,
            )
    except Exception as exc:
        code = exc.code if isinstance(exc, WriteError) else type(exc).__name__
        with factory() as db, db.begin():
            row = db.get(Approval, plan.approval_id, with_for_update=True)
            if row is not None and row.exec_status == "executing":
                row.exec_status = "failed"
                row.exec_error = code[:64]
                meetings.answer_failed(
                    db, plan.action, plan.payload, plan.owner_id, code
                )
                lists.apply_failed(db, plan.action, plan.payload, plan.owner_id)
                audit.append(
                    db,
                    owner_id=plan.owner_id,
                    actor=ACTOR,
                    action="execute.failed",
                    target=Ref.of("approval", plan.approval_id),
                    details={"error": code[:64], "kind": plan.action},
                )
        return f"failed:{code[:40]}"
    with factory() as db, db.begin():
        row = db.get(Approval, plan.approval_id, with_for_update=True)
        if row is None:
            return "missing"
        if row.exec_status != "executing":
            # Swept or failed meanwhile (a lost lease): say what Google did,
            # but never overwrite the recorded status (review round 2).
            audit.append(
                db,
                owner_id=plan.owner_id,
                actor=ACTOR,
                action="execute.done_late",
                target=Ref.of("approval", plan.approval_id),
                details={
                    "kind": plan.action,
                    "status": row.exec_status,
                    "google_id": object_id[:128],
                },
            )
            _record_event(db, plan)  # Google has it, so the Calendar tab shows it
            meetings.record(db, plan.action, plan.payload, plan.owner_id)
            lists.record(db, plan.action, plan.payload, plan.owner_id, plan.approval_id)
            return f"late:{row.exec_status}"
        row.exec_status = "executed"
        row.executed_at = now()
        row.exec_ref = object_id[:128]
        _record_event(db, plan)
        meetings.record(db, plan.action, plan.payload, plan.owner_id)
        lists.record(db, plan.action, plan.payload, plan.owner_id, plan.approval_id)
        audit.append(
            db,
            owner_id=plan.owner_id,
            actor=ACTOR,
            action="execute.done",
            target=Ref.of("approval", plan.approval_id),
            details={"kind": plan.action},
        )
    return "executed"


def _record_event(db: Session, plan: Plan) -> None:
    """An event the executor created goes on the Calendar tab (#365): its
    ``calendar_events`` row is written by code, from the approved payload, in
    the transaction that records the execution. Other actions write
    nothing. One row per approval: if it's already there, nothing is added.
    The caller holds the approval row lock, so two writers can't both pass
    this check. (A unique index can follow with its own migration.)"""
    typed = parse_payload(plan.action, plan.payload)
    if not isinstance(typed, CalendarEventDraft):
        return
    source_ref = f"approval:{plan.approval_id}"
    exists = db.scalar(
        select(CalendarEvent.id).where(
            CalendarEvent.owner_id == plan.owner_id,
            CalendarEvent.source_ref == source_ref,
        )
    )
    if exists is not None:
        return
    db.add(
        CalendarEvent(
            owner_id=plan.owner_id,
            title=typed.title,
            starts_at=typed.start,
            ends_at=typed.end,
            status="confirmed",
            source_ref=source_ref,
        )
    )


def sweep_interrupted(
    factory: sessionmaker[Session], *, older_than: timedelta, now: datetime
) -> int:
    """ADR 0022 D4: an approval stuck in ``executing`` longer than any run can
    last (its job's lease lapsed, or the final write failed) becomes
    ``failed`` (``interrupted``), audited, and is never re-run by itself.
    Returns how many were swept."""
    swept = 0
    with factory() as db, db.begin():
        rows = db.scalars(
            select(Approval)
            .where(
                Approval.exec_status == "executing",
                Approval.exec_started_at < now - older_than,
            )
            .with_for_update(skip_locked=True)
        ).all()
        for row in rows:
            row.exec_status = "failed"
            row.exec_error = "interrupted"
            audit.append(
                db,
                owner_id=row.owner_id,
                actor=ACTOR,
                action="execute.failed",
                target=Ref.of("approval", row.id),
                details={"error": "interrupted", "kind": row.action, "swept": True},
                now=now,
            )
            swept += 1
    return swept
