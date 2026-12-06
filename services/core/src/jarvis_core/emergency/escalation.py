"""When to call (Phase 8, ADR 0038; owner decisions D2, D4).

Every job pass, for each owner with an approved standing approval: a Guardian
finding (ADR 0036) of a kind the owner's rule names, **not acknowledged** in
the app within the rule's wait (10 minutes by default; its push went first),
and less than a day old, gets one queued call. One call per finding (a unique
index), one new call per owner per pass. The executor then re-checks the
standing approval, the number, stop-all and the caps before it dials.

Only trusted findings and acknowledgements count (entries whose hash
verifies with the audit key, ADR 0036), so a forged finding can't cause a
call and a forged acknowledgement can't silence one. The executor re-checks
the finding (trusted, unacknowledged, under a day old) when it dials. Code
only: no agent or model is involved.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit, jobs
from jarvis_core.actions import StandingCallRule, parse_payload
from jarvis_core.db.models import Approval, EmergencyCall
from jarvis_core.security import report
from jarvis_guardian.dlp import Ref

logger = logging.getLogger(__name__)
ACTION = "call.owner_emergency"
ACTOR = "system:emergency"
MAX_AGE = timedelta(hours=24)


def _rules(
    db: Session, now: datetime
) -> list[tuple[uuid.UUID, uuid.UUID, StandingCallRule]]:
    rows = db.scalars(
        select(Approval).where(
            Approval.action == ACTION,
            Approval.mode == "standing",
            Approval.status == "approved",
            Approval.expires_at > now,
        )
    ).all()
    out: list[tuple[uuid.UUID, uuid.UUID, StandingCallRule]] = []
    for row in rows:
        try:
            rule = parse_payload(ACTION, json.loads(row.payload or "{}"))
        except ValueError:
            continue  # the executor would refuse it anyway
        if isinstance(rule, StandingCallRule):
            out.append((row.owner_id, row.id, rule))
    return out


def _queue_one(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    approval_id: uuid.UUID,
    rule: StandingCallRule,
    now: datetime,
) -> uuid.UUID | None:
    wait = timedelta(minutes=rule.wait_minutes)
    with factory() as db, db.begin():
        due = [
            f
            for f in reversed(report.findings(db, owner_id, now))  # oldest first
            if f.kind in rule.triggers
            and not f.acknowledged
            and now - MAX_AGE <= f.ts <= now - wait
        ]
        for finding in due:
            if db.scalar(
                select(EmergencyCall.id).where(
                    EmergencyCall.owner_id == owner_id,
                    EmergencyCall.finding_seq == finding.seq,
                )
            ):
                continue
            call = EmergencyCall(
                owner_id=owner_id,
                approval_id=approval_id,
                number_id=rule.number_id,
                finding_seq=finding.seq,
            )
            db.add(call)
            db.flush()
            jobs.enqueue(db, owner_id=owner_id, kind="emergency_call", key=str(call.id))
            audit.append(
                db,
                owner_id=owner_id,
                actor=ACTOR,
                action="emergency.call.queued",
                target=Ref.of("approval", approval_id),
                details={
                    "call": Ref.of("emergency_call", call.id),
                    "finding_seq": finding.seq,
                    "kind": finding.kind,
                },
                now=now,
            )
            return call.id
    return None


def tick(
    factory: sessionmaker[Session], now: datetime | None = None
) -> list[uuid.UUID]:
    """One pass over every owner with a standing approval. Returns the ids
    of the calls queued."""
    at = now or datetime.now(UTC)
    with factory() as db:
        rules = _rules(db, at)
    queued: list[uuid.UUID] = []
    for owner_id, approval_id, rule in rules:
        try:
            call = _queue_one(factory, owner_id, approval_id, rule, at)
        except IntegrityError:
            continue  # another process queued it first (one call per finding)
        except Exception as exc:
            logger.error(
                "emergency escalation error",
                extra={"owner": Ref.of("user", owner_id), "error": type(exc).__name__},
            )
            continue
        if call is not None:
            queued.append(call)
    return queued
