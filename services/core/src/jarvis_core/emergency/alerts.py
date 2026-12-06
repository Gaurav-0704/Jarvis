"""Repeated emergency pushes (owner decision 2026-12-06, "no telephony";
ADR 0038).

The emergency alarm reaches the owner by **push**, repeated until they mark
the finding as seen in the app:
- **Which findings:** a trusted Guardian finding (ADR 0036) of a calling kind
  (``audit_check_failed``, ``self_audit_failed``, ``recovery_used``; D2),
  unacknowledged and under a day old.
- **The first push** is the monitor's ordinary security alert.
- **The repeats:** the distinct ``emergency_alert`` push, which is sent with
  high urgency and replaces the previous one with a fresh alert, at
  :data:`LADDER` (5, 15 and 30 minutes after the finding), then every hour.
- **Caps:** at most ``emergency_push_max_per_day`` repeats a day per owner,
  and one repeat per owner per pass, however many findings are open.
- **Switches:** the kill switch doesn't stop them (it stops agents, not the
  owner's alarm, D8). Stop-all outbound does, as it stops calls (D8).

Each repeat is a keyed audit entry written by code (rule 5), counted only if
trusted, so a forged row can neither stop the repeats early nor stand in for
one. Code only: no agent, no model, no approval (a push to the owner's own
devices with fixed text, like every Guardian alert).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.actions import CALLING_KINDS
from jarvis_core.db.models import AuditLogEntry, User, UserSettings
from jarvis_core.push import service as push
from jarvis_core.security import monitor, report
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref

logger = logging.getLogger(__name__)
ACTOR = "system:emergency"
SENT = "emergency.push.sent"
LADDER = (timedelta(minutes=5), timedelta(minutes=15), timedelta(minutes=30))
MAX_AGE = timedelta(hours=24)
_LOCK = 0x4A45  # one pass per owner at a time across processes

Notify = Callable[[Session, uuid.UUID, push.Kind, datetime], bool]


def offset(attempt: int) -> timedelta:
    """When the ``attempt``-th repeat (0-based) is due, after the finding."""
    if attempt < len(LADDER):
        return LADDER[attempt]
    return timedelta(hours=attempt - len(LADDER) + 1)


def rungs_due(age: timedelta) -> int:
    """How many rungs of the ladder have passed at ``age`` after the finding."""
    count = 0
    while offset(count) <= age:
        count += 1
    return count


def _sent(db: Session, owner_id: uuid.UUID, since: datetime) -> list[AuditLogEntry]:
    keys = audit.keys()
    rows = db.scalars(
        select(AuditLogEntry).where(
            AuditLogEntry.owner_id == owner_id,
            AuditLogEntry.actor == ACTOR,
            AuditLogEntry.action == SENT,
            AuditLogEntry.ts >= since,
        )
    ).all()
    return [r for r in rows if monitor.trusted(r, keys)]


def _due(
    db: Session, owner_id: uuid.UUID, settings: Settings, now: datetime
) -> tuple[int, int] | None:
    """The (finding seq, attempt) to push now, or None. Records it."""
    flags = db.scalar(select(UserSettings).where(UserSettings.owner_id == owner_id))
    # No settings row is treated as stop-all on, as the executor does.
    if flags is None or flags.outbound_stopped:
        return None
    sent = _sent(db, owner_id, now - MAX_AGE)
    if len(sent) >= settings.emergency_push_max_per_day:
        return None
    # The highest rung pushed per finding. After a gap (stop-all lifted, the
    # server back after a while) only the newest due rung is pushed, once:
    # missed ones are skipped, never sent back to back.
    last: dict[object, int] = {}
    for r in sent:
        if isinstance(r.details, dict):
            seq, rung = r.details.get("finding_seq"), r.details.get("attempt")
            if isinstance(rung, int):
                last[seq] = max(last.get(seq, 0), rung)
    open_ = [
        f
        for f in reversed(report.findings(db, owner_id, now))  # oldest first
        if f.kind in CALLING_KINDS and not f.acknowledged and now - f.ts <= MAX_AGE
    ]
    for finding in open_:
        due = rungs_due(now - finding.ts)
        if due > last.get(finding.seq, 0):
            attempt = due - 1
            audit.append(
                db,
                owner_id=owner_id,
                actor=ACTOR,
                action=SENT,
                target=Ref.of("user", owner_id),
                details={
                    "finding_seq": finding.seq,
                    "kind": finding.kind,
                    "attempt": attempt + 1,
                },
                now=now,
            )
            return finding.seq, attempt + 1
    return None


def tick(
    factory: sessionmaker[Session],
    settings: Settings,
    notify: Notify,
    now: datetime | None = None,
) -> int:
    """One pass over every owner. Returns how many repeats were pushed."""
    at = now or datetime.now(UTC)
    with factory() as db:
        owners = list(db.scalars(select(User.id)))
    pushed = 0
    for owner_id in owners:
        try:
            with factory() as db, db.begin():
                db.execute(select(func.pg_advisory_xact_lock(_LOCK, _key(owner_id))))
                due = _due(db, owner_id, settings, at)
            if due is None:
                continue
            # The repeat is recorded first, then sent (as the monitor does): a
            # failed push never undoes the record, and is not retried early.
            with factory() as db, db.begin():
                if notify(db, owner_id, push.Kind.EMERGENCY_ALERT, at):
                    pushed += 1
        except Exception as exc:
            logger.error(
                "emergency push error",
                extra={"owner": Ref.of("user", owner_id), "error": type(exc).__name__},
            )
    return pushed


def _key(owner_id: uuid.UUID) -> int:
    return int.from_bytes(owner_id.bytes[:4], "big") >> 1
