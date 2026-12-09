"""Answer one peer's free/busy query (Phase 10 slice 4c, D7). **Protected
path.**

The inbox queues a ``freebusy_answers`` row for each query; this is the only
code that answers one. Like :mod:`jarvis_executor.alarm`:

1. One locked transaction, no network. The owner's standing approval for
   **that peer** must be: the owner's, ``approved``, mode ``standing``,
   ``federation.freebusy_answer``, within its year (from signing, capped by
   the signed card expiry plus a year), never withdrawn (a trusted
   ``approval.withdrawn`` entry refuses for good), and signed by the owner's
   passkey over the rule exactly as stored now. The peer must be active.
   Stop-all outbound and the kill switch both stop it (it is no alarm). The
   rule's daily cap allows it, and so do the outbound rate limits (#70,
   recorded in the same step). The blocks are computed from the Jarvis
   calendar's events (all but cancelled ones) and the rule's hours, in the owner's zone
   (:func:`jarvis_core.federation_freebusy.busy_blocks`): times only. Then
   ``sending`` and ``execute.started`` are committed.
2. The send, with no transaction open: one ``freebusy_answer`` envelope
   whose message id is the query's, so the asker can match it.
3. ``sent`` or ``failed``, and its audit entry.

A refusal is recorded (``refused``, a reason code, ``execute.refused``) and
never retried by itself. The blocks sent are not stored. Audit entries hold
ids and codes only.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.actions import FreeBusyRule, parse_payload
from jarvis_core.approvals import canonical_payload, names_peer, payload_hash
from jarvis_core.db.models import (
    Approval,
    AuditLogEntry,
    Device,
    FederationPeer,
    FreeBusyAnswer,
    PeerMessage,
    UserSettings,
)
from jarvis_core.federation_freebusy import (
    ANSWER,
    ANSWER_WITHIN,
    MAX_BLOCKS,
    MAX_EVENTS,
    answer_payload,
    busy_blocks,
    owner_events,
    parse_answer,
    rule_ends,
    window,
)
from jarvis_core.owner_time import owner_zone
from jarvis_core.security import monitor
from jarvis_core.settings import Settings
from jarvis_executor import limits
from jarvis_executor.federation_send import FederationSender
from jarvis_executor.google_write import WriteError
from jarvis_executor.verify import SignatureError, verify_approval
from jarvis_guardian.dlp import Ref

ACTOR = "executor"
DAY = timedelta(days=1)


@dataclass(frozen=True)
class AnswerPlan:
    """What step 1 cleared to send."""

    answer_id: uuid.UUID
    owner_id: uuid.UUID
    peer_id: uuid.UUID
    msg_id: str
    payload: dict[str, Any]


def _audit(
    db: Session,
    answer: FreeBusyAnswer,
    action: str,
    at: datetime,
    approval_id: uuid.UUID | None,
    **details: object,
) -> None:
    audit.append(
        db,
        owner_id=answer.owner_id,
        actor=ACTOR,
        action=action,
        target=(
            Ref.of("approval", approval_id)
            if approval_id
            else Ref.of("freebusy_answer", answer.id)
        ),
        details={
            "kind": ANSWER,
            "answer": Ref.of("freebusy_answer", answer.id),
            "peer": Ref.of("federation_peer", answer.peer_id),
            **details,
        },
        now=at,
    )


def _refuse(
    db: Session,
    answer: FreeBusyAnswer,
    code: str,
    at: datetime,
    approval_id: uuid.UUID | None = None,
) -> str:
    answer.status = "refused"
    answer.reason = code
    _audit(db, answer, "execute.refused", at, approval_id, reason=code)
    return f"refused:{code}"


def _withdrawn(db: Session, owner_id: uuid.UUID, approval_id: uuid.UUID) -> bool:
    """Whether a trusted ``approval.withdrawn`` entry names this approval:
    a withdrawal stays final even if the row's status is flipped back."""
    rows = db.scalars(
        select(AuditLogEntry).where(
            AuditLogEntry.owner_id == owner_id,
            AuditLogEntry.action == "approval.withdrawn",
            AuditLogEntry.target == Ref.of("approval", approval_id),
        )
    ).all()
    keys = audit.keys()
    return any(monitor.trusted(r, keys) for r in rows)


def _standing(db: Session, owner_id: uuid.UUID, peer_id: uuid.UUID) -> Approval | None:
    """The owner's newest approved standing approval naming ``peer_id``."""
    rows = db.scalars(
        select(Approval)
        .where(
            Approval.owner_id == owner_id,
            Approval.action == ANSWER,
            Approval.mode == "standing",
            Approval.status == "approved",
        )
        .order_by(Approval.decided_at.desc())
        .with_for_update()
    ).all()
    return next((r for r in rows if names_peer(r, peer_id)), None)


def _used_today(db: Session, answer: FreeBusyAnswer, at: datetime) -> int:
    # Every answer cleared to send counts: in flight, sent, or failed after
    # the peer may have received it.
    return int(
        db.scalar(
            select(func.count())
            .select_from(FreeBusyAnswer)
            .where(
                FreeBusyAnswer.owner_id == answer.owner_id,
                FreeBusyAnswer.peer_id == answer.peer_id,
                FreeBusyAnswer.status.in_(("sending", "sent", "failed")),
                FreeBusyAnswer.started_at > at - DAY,
            )
        )
        or 0
    )


def prepare(
    db: Session, settings: Settings, answer_id: uuid.UUID, at: datetime
) -> AnswerPlan | str:
    """Step 1 (see the module docstring)."""
    answer = db.scalar(
        select(FreeBusyAnswer).where(FreeBusyAnswer.id == answer_id).with_for_update()
    )
    if answer is None:
        return "missing"
    if answer.status != "queued":
        return f"already:{answer.status}"
    if settings.federation_origin is None:
        return _refuse(db, answer, "federation_off", at)
    peer = db.get(FederationPeer, answer.peer_id)
    if peer is None or peer.owner_id != answer.owner_id or peer.status != "active":
        return _refuse(db, answer, "no_peer", at)
    query = db.get(PeerMessage, answer.query_id)
    if query is None or query.peer_id != peer.id or query.kind != "freebusy_query":
        return _refuse(db, answer, "no_query", at)
    if query.received_at < at - ANSWER_WITHIN:
        # The asker drops an answer this late, so sending it would only use
        # up the cap (review of slice 4c).
        return _refuse(db, answer, "stale", at)
    row = _standing(db, answer.owner_id, peer.id)
    if row is None:
        # The usual case for a peer the owner hasn't agreed to answer.
        return _refuse(db, answer, "no_standing", at)
    answer.approval_id = row.id
    if _withdrawn(db, answer.owner_id, row.id):
        return _refuse(db, answer, "not_approved", at, row.id)
    ends = rule_ends(row)
    if ends is None or ends <= at:
        # A year from signing, capped by the signed card expiry plus a year.
        return _refuse(db, answer, "expired", at, row.id)
    flags = db.scalar(
        select(UserSettings).where(UserSettings.owner_id == answer.owner_id)
    )
    if flags is None or flags.outbound_stopped:
        return _refuse(db, answer, "outbound_stopped", at, row.id)
    if flags.kill_switch:
        return _refuse(db, answer, "kill_switch", at, row.id)
    device = db.get(Device, row.device_id) if row.device_id else None
    try:
        verify_approval(
            row, device, rp_id=settings.rp_id, origins=settings.allowed_origins
        )
    except SignatureError as exc:
        return _refuse(db, answer, exc.code, at, row.id)
    if row.payload is None or payload_hash(row.payload) != row.payload_hash:
        return _refuse(db, answer, "payload_changed", at, row.id)
    try:
        rule = parse_payload(ANSWER, json.loads(row.payload))
    except ValueError:
        return _refuse(db, answer, "invalid_payload", at, row.id)
    if (
        not isinstance(rule, FreeBusyRule)
        or canonical_payload(rule.model_dump(mode="json")) != row.payload
        or rule.peer_id != peer.id
    ):
        return _refuse(db, answer, "invalid_payload", at, row.id)
    # One owner's answers are checked one at a time: the cap counts rows a
    # concurrent answer would otherwise add after this read.
    limits.lock_owner(db, answer.owner_id)
    if _used_today(db, answer, at) >= rule.max_per_day:
        return _refuse(db, answer, "cap_per_day", at, row.id)
    start, end = window(at, rule)
    events = owner_events(db, answer.owner_id, start, end)
    if len(events) > MAX_EVENTS:
        return _refuse(db, answer, "too_many_events", at, row.id)
    blocks = busy_blocks(
        events,
        start=start,
        end=end,
        zone=owner_zone(db, answer.owner_id),
        day_start=rule.day_start,
        day_end=rule.day_end,
    )
    if len(blocks) > MAX_BLOCKS:
        return _refuse(db, answer, "too_many_blocks", at, row.id)
    code = limits.check_and_record(
        db,
        owner_id=answer.owner_id,
        kind=ANSWER,
        recipients=[f"freebusy:{peer.id}"],
        approval_id=row.id,
        now=at,
    )
    if code is not None:
        return _refuse(db, answer, code, at, row.id)
    payload = answer_payload(blocks, start, end)
    try:
        # Defence in depth: what leaves passes the same strict check a
        # receiver applies (times only), whatever builds it in future.
        parse_answer(payload, at)
    except ValueError:
        return _refuse(db, answer, "bad_answer", at, row.id)
    answer.status = "sending"
    answer.started_at = at
    _audit(db, answer, "execute.started", at, row.id, blocks=len(blocks))
    return AnswerPlan(answer.id, answer.owner_id, peer.id, query.msg_id, payload)


def execute_freebusy(
    factory: sessionmaker[Session],
    settings: Settings,
    answer_id: uuid.UUID,
    *,
    sender: FederationSender | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """Answer one queued query. Returns an outcome code for the job."""
    with factory() as db, db.begin():
        plan = prepare(db, settings, answer_id, now())
    if not isinstance(plan, AnswerPlan):
        return plan
    failed: str | None = None
    try:
        (sender or FederationSender()).send_kind(
            factory,
            plan.owner_id,
            plan.peer_id,
            kind="freebusy_answer",
            payload=plan.payload,
            msg_id=plan.msg_id,
            now=now(),
            own_origin=settings.federation_origin,
        )
    except WriteError as exc:
        failed = exc.code[:64]
    except Exception as exc:  # unexpected: recorded as a failure, never retried
        failed = type(exc).__name__[:64]
    with factory() as db, db.begin():
        answer = db.get(FreeBusyAnswer, plan.answer_id, with_for_update=True)
        if answer is None:
            return "missing"
        at = now()
        if answer.status != "sending":
            _audit(
                db,
                answer,
                "execute.done_late",
                at,
                answer.approval_id,
                outcome="failed" if failed is not None else "sent",
            )
            return f"late:{answer.status}"
        if failed is not None:
            answer.status = "failed"
            answer.reason = failed
            _audit(db, answer, "execute.failed", at, answer.approval_id, error=failed)
            return f"failed:{failed[:40]}"
        answer.status = "sent"
        answer.sent_at = at
        _audit(db, answer, "execute.done", at, answer.approval_id)
    return "sent"


def sweep_answers(
    factory: sessionmaker[Session], *, older_than: timedelta, now: datetime
) -> int:
    """An answer stuck in ``sending`` (its job's lease lapsed) becomes
    ``failed`` (``interrupted``), audited, and is never sent again by
    itself. Returns how many."""
    swept = 0
    with factory() as db, db.begin():
        stale = db.scalars(
            select(FreeBusyAnswer)
            .where(
                FreeBusyAnswer.status == "sending",
                FreeBusyAnswer.started_at < now - older_than,
            )
            .with_for_update(skip_locked=True)
        ).all()
        for answer in stale:
            answer.status = "failed"
            answer.reason = "interrupted"
            _audit(
                db,
                answer,
                "execute.failed",
                now,
                answer.approval_id,
                error="interrupted",
            )
            swept += 1
    return swept
