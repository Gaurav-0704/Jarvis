"""Guardian monitor (#143, ADR 0036): fixed code rules over the activity log.

Every ``guardian_monitor_minutes`` (one process at a time), for each owner:

1. read the owner's activity-log entries from the last
   ``guardian_lookback_hours``, keeping only entries whose hash verifies
   with the audit key (:func:`trusted`): a row inserted without the key is
   neither a signal nor a finding;
2. apply the rules (:func:`rules`): bursts of sign-in, step-up or scope-guard
   failures, and single security events (a recovery, a new passkey, a
   revoked device, the kill switch turned off, the model budget stopped, a
   failed activity-log check);
3. record each new finding as a ``guardian.finding`` entry (kind, severity,
   first and last seq, count: ids and counts only) and send the fixed
   ``security_alert`` push, at most once a day per kind per owner;
4. on Monday morning in the owner's time zone, send the fixed weekly
   ``security_report`` push once (``guardian.report.sent``).

The monitor has no model call and no action path: it never revokes, signs
out, changes settings or the kill switch. "Already found" and "already
alerted" are read only from trusted ``guardian.*`` entries, so a forged row
can't silence an alert (ADR 0036).
"""

from __future__ import annotations

import hmac
import logging
import uuid
from collections import deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.db.models import AuditLogEntry, User
from jarvis_core.owner_time import owner_zone
from jarvis_core.push import service as push
from jarvis_core.selfaudit import run_all
from jarvis_core.selfaudit.results import Status, counts
from jarvis_core.settings import Settings
from jarvis_guardian.audit import AuditKeys, AuditRecord, compute_hash
from jarvis_guardian.dlp import Ref

logger = logging.getLogger(__name__)

ACTOR = "system:guardian"
FINDING = "guardian.finding"
REPORT_SENT = "guardian.report.sent"
SELF_AUDIT = "guardian.self_audit"
SELF_AUDIT_FAILED = "guardian.self_audit.failed"
SELF_AUDIT_EVERY = timedelta(hours=24)
ACK = "guardian.finding.ack"
ALERT_EVERY = timedelta(hours=24)
REPORT_WEEKDAY = 0  # Monday
REPORT_WINDOW_HOURS = 4  # from guardian_report_hour
_LOCK = 0x4A47  # advisory lock: one monitor at a time across processes

Notify = Callable[[Session, uuid.UUID, push.Kind, datetime], None]


class Kind(StrEnum):
    """Every kind of finding. Fixed: the app shows a fixed text per kind."""

    LOGIN_FAILURES = "login_failures"
    STEP_UP_FAILURES = "step_up_failures"
    SCOPE_BLOCKS = "scope_blocks"
    RECOVERY_USED = "recovery_used"
    RECOVERY_FAILED = "recovery_failed"
    PASSKEY_ADDED = "passkey_added"
    DEVICE_REVOKED = "device_revoked"
    KILL_SWITCH_OFF = "kill_switch_off"
    BUDGET_STOPPED = "budget_stopped"
    AUDIT_CHECK_FAILED = "audit_check_failed"
    SELF_AUDIT_FAILED = "self_audit_failed"


class Severity(StrEnum):
    """How urgent a finding is."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass(frozen=True)
class Rule:
    """``threshold`` matching entries within ``window`` make one finding
    (a threshold of 1: every matching entry is one)."""

    kind: Kind
    actions: frozenset[str]
    severity: Severity
    threshold: int = 1
    window: timedelta = timedelta(0)


def rules(settings: Settings) -> tuple[Rule, ...]:
    """The monitor's rules, with the thresholds from settings (decision D3)."""
    failures = timedelta(minutes=settings.guardian_failure_minutes)
    return (
        Rule(
            Kind.LOGIN_FAILURES,
            frozenset({"auth.login.failed"}),
            Severity.WARNING,
            settings.guardian_failure_burst,
            failures,
        ),
        Rule(
            Kind.STEP_UP_FAILURES,
            frozenset({"auth.step_up.failed"}),
            Severity.WARNING,
            settings.guardian_failure_burst,
            failures,
        ),
        Rule(
            Kind.SCOPE_BLOCKS,
            frozenset({"scope.blocked"}),
            Severity.WARNING,
            settings.guardian_scope_burst,
            timedelta(minutes=settings.guardian_scope_minutes),
        ),
        Rule(
            Kind.RECOVERY_USED, frozenset({"auth.recovery.complete"}), Severity.WARNING
        ),
        Rule(
            Kind.RECOVERY_FAILED, frozenset({"auth.recovery.failed"}), Severity.WARNING
        ),
        Rule(Kind.PASSKEY_ADDED, frozenset({"auth.device.add"}), Severity.INFO),
        Rule(Kind.DEVICE_REVOKED, frozenset({"auth.device.revoke"}), Severity.INFO),
        Rule(
            Kind.KILL_SWITCH_OFF,
            frozenset({"settings.kill_switch.off"}),
            Severity.WARNING,
        ),
        Rule(Kind.BUDGET_STOPPED, frozenset({"llm.budget_stop"}), Severity.INFO),
        Rule(
            Kind.AUDIT_CHECK_FAILED,
            frozenset({"audit.verify.failed"}),
            Severity.CRITICAL,
        ),
        # The monitor's own daily self-audit run, on the first owner's log (D2).
        Rule(Kind.SELF_AUDIT_FAILED, frozenset({SELF_AUDIT_FAILED}), Severity.CRITICAL),
    )


@dataclass(frozen=True)
class Event:
    """A trusted activity-log entry, as the rules see it."""

    seq: int
    ts: datetime
    actor: str
    action: str
    details: Any


@dataclass(frozen=True)
class Detected:
    """A finding the rules produced, before it is recorded."""

    kind: Kind
    severity: Severity
    first_seq: int
    last_seq: int
    count: int


def trusted(row: AuditLogEntry, keys: AuditKeys | None) -> bool:
    """Whether ``row``'s own hash verifies: keyed with a known key when keys
    are set (a row written without the key fails), plain SHA-256 otherwise.
    The chain as a whole is the hourly job's to verify (ADR 0015)."""
    if (keys is None) != (row.hash_kid is None):
        return False
    record = AuditRecord(
        owner_id=str(row.owner_id),
        seq=row.seq,
        ts=row.ts,
        actor=row.actor,
        action=row.action,
        target=row.target,
        details=row.details,
        prev_hash=row.prev_hash,
        hash=row.hash,
        kid=row.hash_kid,
    )
    try:
        return hmac.compare_digest(compute_hash(record, keys), row.hash)
    except Exception:  # an unknown key id or a malformed row is not trusted
        return False


def detect(
    events: Sequence[Event], rule_set: Iterable[Rule], since: datetime
) -> list[Detected]:
    """Apply the rules to ``events`` (seq order). A burst is reported at the
    entry where the count in its trailing window first reaches the threshold;
    only crossings whose history is fully inside the scanned range (two
    windows after ``since``) count, so a rescan finds the same crossing."""
    found: list[Detected] = []
    for rule in rule_set:
        # The monitor's own entries are never signals, except its self-audit run.
        matching = [
            e
            for e in events
            if e.action in rule.actions
            and (e.actor != ACTOR or e.action == SELF_AUDIT_FAILED)
        ]
        if rule.threshold <= 1:
            found += [
                Detected(rule.kind, rule.severity, e.seq, e.seq, 1)
                for e in matching
                if e.ts >= since
            ]
            continue
        window: deque[Event] = deque()
        current: Detected | None = None
        previous_count = 0
        for e in matching:
            while window and window[0].ts <= e.ts - rule.window:
                window.popleft()
            window.append(e)
            count = len(window)
            if count < rule.threshold:
                current = None
            elif previous_count < rule.threshold:
                # The crossing. Reported only when its history was scanned.
                current = None
                if e.ts >= since + 2 * rule.window:
                    current = Detected(rule.kind, rule.severity, e.seq, e.seq, count)
                    found.append(current)
            elif current is not None:
                current = replace(current, last_seq=e.seq, count=current.count + 1)
                found[-1] = current
            previous_count = count
    return sorted(found, key=lambda d: d.first_seq)


def _events(
    db: Session, owner_id: uuid.UUID, since: datetime, keys: AuditKeys | None
) -> list[Event]:
    rows = db.scalars(
        select(AuditLogEntry)
        .where(AuditLogEntry.owner_id == owner_id, AuditLogEntry.ts >= since)
        .order_by(AuditLogEntry.seq)
    ).all()
    return [
        Event(r.seq, r.ts, r.actor, r.action, r.details)
        for r in rows
        if trusted(r, keys)
    ]


def _recorded(events: Sequence[Event]) -> list[Event]:
    """The monitor's own trusted finding entries."""
    return [e for e in events if e.actor == ACTOR and e.action == FINDING]


def _detail(event: Event, key: str) -> Any:
    return event.details.get(key) if isinstance(event.details, dict) else None


def _kind_of(event: Event) -> str | None:
    kind = _detail(event, "kind")
    return kind if isinstance(kind, str) else None


@dataclass(frozen=True)
class OwnerResult:
    """What one monitor pass did for one owner (ids and counts only)."""

    owner_id: uuid.UUID
    new_findings: tuple[Kind, ...] = ()
    alerted: tuple[Kind, ...] = ()
    report_sent: bool = False


def _check_owner(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    settings: Settings,
    notify: Notify,
    now: datetime,
) -> OwnerResult:
    keys = audit.keys()
    lookback = timedelta(hours=settings.guardian_lookback_hours)
    since = now - lookback
    with factory() as db:
        # Findings from before the lookback count too, so read further back.
        events = _events(db, owner_id, since - ALERT_EVERY - lookback, keys)
        zone = owner_zone(db, owner_id)
    recent = [e for e in events if e.ts >= since]
    recorded = _recorded(events)
    seen = {(_kind_of(e), _detail(e, "first_seq")) for e in recorded}
    last_alert: dict[str, datetime] = {}
    for e in recorded:
        kind = _kind_of(e)
        if kind and _detail(e, "alerted") is True and e.ts <= now:
            last_alert[kind] = max(e.ts, last_alert.get(kind, e.ts))
    new = [
        d
        for d in detect(recent, rules(settings), since)
        if (d.kind.value, d.first_seq) not in seen
    ]
    alerted: list[Kind] = []
    for d in new:
        last = last_alert.get(d.kind.value)
        alert = last is None or now - last >= ALERT_EVERY
        with factory() as db, db.begin():
            audit.append(
                db,
                owner_id=owner_id,
                actor=ACTOR,
                action=FINDING,
                target=Ref.of("user", owner_id),
                details={
                    "kind": d.kind.value,
                    "severity": d.severity.value,
                    "first_seq": d.first_seq,
                    "last_seq": d.last_seq,
                    "count": d.count,
                    "alerted": alert,
                },
                now=now,
            )
        if alert:
            last_alert[d.kind.value] = now
            alerted.append(d.kind)
            _notify(factory, notify, owner_id, push.Kind.SECURITY_ALERT, now)
    sent = _weekly_report(factory, owner_id, events, zone, settings, notify, now)
    return OwnerResult(owner_id, tuple(d.kind for d in new), tuple(alerted), sent)


def report_week(now: datetime, zone: Any, settings: Settings) -> str | None:
    """The ISO week whose report is due at ``now`` (Monday from
    ``guardian_report_hour`` for a few hours, owner's time), else None."""
    local = now.astimezone(zone)
    start = settings.guardian_report_hour
    if local.weekday() != REPORT_WEEKDAY or not (
        start <= local.hour < start + REPORT_WINDOW_HOURS
    ):
        return None
    year, week, _ = local.isocalendar()
    return f"{year}-W{week:02d}"


def _weekly_report(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    events: Sequence[Event],
    zone: Any,
    settings: Settings,
    notify: Notify,
    now: datetime,
) -> bool:
    week = report_week(now, zone, settings)
    if week is None:
        return False
    if any(
        e.actor == ACTOR and e.action == REPORT_SENT and _detail(e, "week") == week
        for e in events
    ):
        return False
    with factory() as db, db.begin():
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action=REPORT_SENT,
            target=Ref.of("user", owner_id),
            details={"week": week},
            now=now,
        )
    _notify(factory, notify, owner_id, push.Kind.SECURITY_REPORT, now)
    return True


def _notify(
    factory: sessionmaker[Session],
    notify: Notify,
    owner_id: uuid.UUID,
    kind: push.Kind,
    now: datetime,
) -> None:
    """The push goes after the finding is committed, in its own
    transaction; a failed push never undoes or repeats a finding."""
    try:
        with factory() as db, db.begin():
            notify(db, owner_id, kind, now)
    except Exception as exc:
        logger.warning("guardian push failed", extra={"error": type(exc).__name__})


def first_owner(db: Session) -> uuid.UUID | None:
    """The account that set up the instance: the only one shown instance-wide
    results (decision D2, 2026-12-05)."""
    return db.scalar(select(User.id).order_by(User.created_at, User.id).limit(1))


def latest_self_audit(db: Session, owner_id: uuid.UUID) -> AuditLogEntry | None:
    """The newest trusted self-audit record on ``owner_id``'s log."""
    keys = audit.keys()
    rows = db.scalars(
        select(AuditLogEntry)
        .where(
            AuditLogEntry.owner_id == owner_id,
            AuditLogEntry.actor == ACTOR,
            AuditLogEntry.action.in_((SELF_AUDIT, SELF_AUDIT_FAILED)),
        )
        .order_by(AuditLogEntry.seq.desc())
    ).all()
    # Every candidate, newest first: forged rows on top can't hide the real one.
    return next((r for r in rows if trusted(r, keys)), None)


def _daily_self_audit(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    settings: Settings,
    now: datetime,
) -> bool:
    """Run the self-audit (#140) once a day, without the HTTP probe (the
    server doesn't probe itself), and record the result on the first owner's
    log: counts and fixed check ids only. A ``fail`` becomes a finding on the
    same pass (decision D5)."""
    with factory() as db:
        last = latest_self_audit(db, owner_id)
    if last is not None and last.ts <= now < last.ts + SELF_AUDIT_EVERY:
        return False
    engine = factory.kw.get("bind")
    results = run_all(settings, engine=engine, url=None)
    summary = counts(results)
    failed = sorted(r.check for r in results if r.status is Status.FAIL)
    warned = sorted(r.check for r in results if r.status is Status.WARN)
    with factory() as db, db.begin():
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action=SELF_AUDIT_FAILED if failed else SELF_AUDIT,
            target=Ref.of("user", owner_id),
            details={**summary, "failed": failed, "warned": warned},
            now=now,
        )
    return True


def run(
    factory: sessionmaker[Session],
    settings: Settings,
    notify: Notify,
    now: datetime | None = None,
) -> list[OwnerResult]:
    """One monitor pass over every owner."""
    at = now or datetime.now(UTC)
    with factory() as db:
        owners = list(db.scalars(select(User.id).order_by(User.created_at)))
    with factory() as db:
        first = first_owner(db)
    if first is not None:
        try:
            _daily_self_audit(factory, first, settings, at)
        except Exception as exc:
            logger.error(
                "guardian self-audit error", extra={"error": type(exc).__name__}
            )
    results: list[OwnerResult] = []
    for owner_id in owners:
        try:
            results.append(_check_owner(factory, owner_id, settings, notify, at))
        except Exception as exc:
            # One owner's failure must not stop the others being checked.
            logger.error(
                "guardian monitor error",
                extra={"owner": Ref.of("user", owner_id), "error": type(exc).__name__},
            )
    return results


class Scheduler:
    """Runs :func:`run` every ``guardian_monitor_minutes``, one process at a time."""

    def __init__(self, minutes: int) -> None:
        self._every = timedelta(minutes=minutes)
        self._last: datetime | None = None

    def due(self, now: datetime) -> bool:
        """Whether a pass is due."""
        return self._last is None or now - self._last >= self._every

    def tick(
        self,
        factory: sessionmaker[Session],
        settings: Settings,
        notify: Notify,
        now: datetime | None = None,
    ) -> list[OwnerResult] | None:
        """Run if due and no other process holds the lock; None if skipped."""
        at = now or datetime.now(UTC)
        if not self.due(at):
            return None
        self._last = at
        with factory() as db:
            if not db.scalar(select(func.pg_try_advisory_lock(_LOCK))):
                db.rollback()
                return None
            # The lock is per connection: end the transaction now so it isn't
            # left open across the whole pass (and its pushes).
            db.commit()
            try:
                return run(factory, settings, notify, at)
            finally:
                db.execute(select(func.pg_advisory_unlock(_LOCK)))
                db.commit()
