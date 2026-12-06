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
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.db.models import AuditLogEntry, User
from jarvis_core.owner_time import owner_zone
from jarvis_core.push import service as push
from jarvis_core.security import backups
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
BACKUP_OK = "guardian.backup.ok"
BACKUP_FAILED = "guardian.backup.failed"
BACKUP_STALE = "guardian.backup.stale"
BACKUP_SUSPECT = "guardian.backup.suspect"
# The monitor's own entries that are signals for its rules (all others aren't).
OWN_SIGNALS = frozenset(
    {"guardian.self_audit.failed", BACKUP_FAILED, BACKUP_STALE, BACKUP_SUSPECT}
)
COULD_NOT_RUN = "self_audit.could_not_run"  # a fixed id in place of check ids
ACK = "guardian.finding.ack"
ALERT_EVERY = timedelta(hours=24)
REPORT_WEEKDAY = 0  # Monday
REPORT_WINDOW_HOURS = 4  # from guardian_report_hour
_LOCK = 0x4A47  # advisory lock: one monitor at a time across processes

# Sends one fixed push; True only if at least one device took it.
Notify = Callable[[Session, uuid.UUID, push.Kind, datetime], bool]
ALERT_SENT = "guardian.alert.sent"
SCAN = "guardian.scan"
BUSY_LIMIT = 3  # consecutive passes another holder kept the lock: report it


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
    EMERGENCY_CALL_BLOCKED = "emergency_call_blocked"
    BACKUP_FAILED = "backup_failed"
    BACKUP_STALE = "backup_stale"
    BACKUP_SUSPECT = "backup_suspect"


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
        # The executor couldn't place an emergency call for a reason only the
        # owner can fix (ADR 0038): sign the standing approval again, or
        # re-verify the number. Never a calling kind itself.
        Rule(
            Kind.EMERGENCY_CALL_BLOCKED,
            frozenset({"emergency.call.blocked"}),
            Severity.WARNING,
        ),
        # Backups (#150, ADR 0037), from the backup cycle's status file.
        Rule(Kind.BACKUP_FAILED, frozenset({BACKUP_FAILED}), Severity.WARNING),
        Rule(Kind.BACKUP_STALE, frozenset({BACKUP_STALE}), Severity.WARNING),
        # A new dump much smaller than the backups kept: maybe the database
        # was reset; the cycle stopped pruning (ADR 0037).
        Rule(Kind.BACKUP_SUSPECT, frozenset({BACKUP_SUSPECT}), Severity.WARNING),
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
    events: Sequence[Event],
    rule_set: Iterable[Rule],
    since: datetime,
    after_seq: int | None = None,
) -> list[Detected]:
    """Apply the rules to ``events`` (seq order). A burst is reported at the
    entry where the count in its trailing window first reaches the threshold;
    only crossings whose history is fully inside the scanned range (two
    windows after ``since``) count, so a rescan finds the same crossing.
    Single events are taken after the scan cursor ``after_seq`` whatever
    their age (an outage longer than the lookback loses none); before the
    first scan, those since ``since``."""
    found: list[Detected] = []
    for rule in rule_set:
        # The monitor's own entries are never signals, except its self-audit run.
        matching = [
            e
            for e in events
            if e.action in rule.actions
            and (e.actor != ACTOR or e.action in OWN_SIGNALS)
        ]
        if rule.threshold <= 1:
            found += [
                Detected(rule.kind, rule.severity, e.seq, e.seq, 1)
                for e in matching
                if (e.seq > after_seq if after_seq is not None else e.ts >= since)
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
    db: Session,
    owner_id: uuid.UUID,
    since: datetime,
    keys: AuditKeys | None,
    after_seq: int | None = None,
) -> list[Event]:
    """Trusted entries from ``since``, plus every one after ``after_seq``."""
    window = AuditLogEntry.ts >= since
    if after_seq is not None:
        window = window | (AuditLogEntry.seq > after_seq)
    rows = db.scalars(
        select(AuditLogEntry)
        .where(AuditLogEntry.owner_id == owner_id, window)
        .order_by(AuditLogEntry.seq)
    ).all()
    return [
        Event(r.seq, r.ts, r.actor, r.action, r.details)
        for r in rows
        if trusted(r, keys)
    ]


def _latest_trusted(
    db: Session, owner_id: uuid.UUID, actions: tuple[str, ...]
) -> AuditLogEntry | None:
    """The newest trusted monitor entry with one of ``actions``. Every
    candidate is checked, newest first, so forged rows on top can't hide it."""
    keys = audit.keys()
    rows = db.scalars(
        select(AuditLogEntry)
        .where(
            AuditLogEntry.owner_id == owner_id,
            AuditLogEntry.actor == ACTOR,
            AuditLogEntry.action.in_(actions),
        )
        .order_by(AuditLogEntry.seq.desc())
    ).all()
    return next((r for r in rows if trusted(r, keys)), None)


def scan_cursor(db: Session, owner_id: uuid.UUID) -> int | None:
    """The last seq a pass recorded having scanned (a trusted ``guardian.scan``
    entry), or None before the first."""
    row = _latest_trusted(db, owner_id, (SCAN,))
    if row is None or not isinstance(row.details, dict):
        return None
    upto = row.details.get("upto")
    return upto if isinstance(upto, int) and not isinstance(upto, bool) else None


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
        cursor = scan_cursor(db, owner_id)
        # Findings and alerts from before the lookback count too.
        events = _events(db, owner_id, since - ALERT_EVERY - lookback, keys, cursor)
        zone = owner_zone(db, owner_id)
    scanned = [
        e for e in events if e.ts >= since or (cursor is not None and e.seq > cursor)
    ]
    seen = {(_kind_of(e), _detail(e, "first_seq")) for e in _recorded(events)}
    new = [
        d
        for d in detect(scanned, rules(settings), since, cursor)
        if (d.kind.value, d.first_seq) not in seen
    ]
    for d in new:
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
                },
                now=now,
            )
    alerted = _alert_pending(factory, owner_id, notify, now, lookback)
    sent = _weekly_report(factory, owner_id, events, zone, settings, notify, now)
    _advance_cursor(factory, owner_id, events, cursor, now)
    return OwnerResult(owner_id, tuple(d.kind for d in new), alerted, sent)


REALERT_FACTOR = 3  # a later finding this many times larger pushes again
REALERT_CAP = 3  # pushes per kind per day, for non-critical kinds
_RANK = {Severity.INFO.value: 0, Severity.WARNING.value: 1, Severity.CRITICAL.value: 2}


@dataclass(frozen=True)
class _Seen:
    seq: int
    ts: datetime
    severity: str
    count: int


def _alert_pending(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    notify: Notify,
    now: datetime,
    lookback: timedelta,
) -> tuple[Kind, ...]:
    """Push for each kind whose newest finding came after that kind's last
    delivered alert. When (owner decision #199, 2026-12-05, refining D3):

    * a **critical** finding (activity-log or self-audit failure) always
      pushes: no daily limit;
    * otherwise the first in a day pushes; a later one the same day pushes
      again only if it is more severe, or at least :data:`REALERT_FACTOR`
      times larger, than the finding last alerted, and at most
      :data:`REALERT_CAP` pushes per kind per day. So a decoy can't spend
      the day's alert and hide a real attack.

    An alert counts only after a device took the push (a trusted
    ``guardian.alert.sent`` entry naming the finding), so a failed push is
    retried on the next pass instead of silencing the kind."""
    keys = audit.keys()
    with factory() as db:
        rows = db.scalars(
            select(AuditLogEntry)
            .where(
                AuditLogEntry.owner_id == owner_id,
                AuditLogEntry.actor == ACTOR,
                AuditLogEntry.action.in_((FINDING, ALERT_SENT)),
                AuditLogEntry.ts >= now - lookback - ALERT_EVERY,
            )
            .order_by(AuditLogEntry.seq)
        ).all()
        trusted_rows = [r for r in rows if trusted(r, keys)]
    findings: dict[int, _Seen] = {}
    newest: dict[str, _Seen] = {}
    alerts: dict[str, list[tuple[int, datetime, int | None]]] = {}
    for r in trusted_rows:
        d = r.details if isinstance(r.details, dict) else {}
        kind = d.get("kind")
        if not isinstance(kind, str):
            continue
        if r.action == ALERT_SENT and r.ts <= now:
            ref = d.get("finding_seq")
            alerts.setdefault(kind, []).append(
                (r.seq, r.ts, ref if isinstance(ref, int) else None)
            )
        elif r.action == FINDING:
            count = d.get("count")
            seen = _Seen(
                r.seq,
                r.ts,
                str(d.get("severity")),
                count if isinstance(count, int) and not isinstance(count, bool) else 1,
            )
            findings[r.seq] = seen
            if r.ts >= now - lookback:
                newest[kind] = seen
    out: list[Kind] = []
    for kind, latest in sorted(newest.items()):
        sent = alerts.get(kind, [])
        if sent and latest.seq < sent[-1][0]:
            continue  # already alerted after this finding
        if not _should_push(latest, sent, findings, now):
            continue
        if not _notify(factory, notify, owner_id, push.Kind.SECURITY_ALERT, now):
            continue  # not delivered: try again next pass
        with factory() as db, db.begin():
            audit.append(
                db,
                owner_id=owner_id,
                actor=ACTOR,
                action=ALERT_SENT,
                target=Ref.of("user", owner_id),
                details={"kind": kind, "finding_seq": latest.seq},
                now=now,
            )
        out.append(Kind(kind))
    return tuple(out)


def _should_push(
    latest: _Seen,
    sent: list[tuple[int, datetime, int | None]],
    findings: dict[int, _Seen],
    now: datetime,
) -> bool:
    if latest.severity == Severity.CRITICAL.value:
        return True  # #199: no daily limit for critical kinds
    today = [a for a in sent if now - a[1] < ALERT_EVERY]
    if not today:
        return True
    if len(today) >= REALERT_CAP:
        return False
    alerted = findings.get(today[-1][2]) if today[-1][2] is not None else None
    if alerted is None:
        return False  # can't compare with what was alerted: wait for tomorrow
    return (
        _RANK.get(latest.severity, 0) > _RANK.get(alerted.severity, 0)
        or latest.count >= REALERT_FACTOR * alerted.count
    )


def _advance_cursor(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    events: Sequence[Event],
    cursor: int | None,
    now: datetime,
) -> None:
    """Record how far this pass scanned: every entry it read except earlier
    scan markers. Covering the monitor's own entries too (self-audit, backup
    and finding entries) keeps the "after the cursor" part of each read small;
    before, it grew with every own entry (no duplicates came of it: the
    finding entries were read along with their signals). Written only when
    something new was read, so a quiet log doesn't grow (the marker itself
    is excluded, so the next pass writes nothing)."""
    activity = [e.seq for e in events if e.action != SCAN]
    if not activity or (cursor is not None and max(activity) <= cursor):
        return
    with factory() as db, db.begin():
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action=SCAN,
            target=Ref.of("user", owner_id),
            details={"upto": max(activity)},
            now=now,
        )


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
    if not _notify(factory, notify, owner_id, push.Kind.SECURITY_REPORT, now):
        return False  # not delivered: try again while the window is open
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
    return True


def _notify(
    factory: sessionmaker[Session],
    notify: Notify,
    owner_id: uuid.UUID,
    kind: push.Kind,
    now: datetime,
) -> bool:
    """One push in its own transaction, after the finding is committed. True
    only if a device took it; a failure never undoes a finding."""
    try:
        with factory() as db, db.begin():
            return notify(db, owner_id, kind, now)
    except Exception as exc:
        logger.warning("guardian push failed", extra={"error": type(exc).__name__})
        return False


def push_sender(settings: Settings) -> Notify:
    """The real :data:`Notify`: Web Push with the fixed payload; False when
    push isn't configured or no device accepted it."""

    def send(db: Session, owner_id: uuid.UUID, kind: push.Kind, now: datetime) -> bool:
        try:
            result = push.send(db, settings, owner_id=owner_id, kind=kind, now=now)
        except push.PushNotConfiguredError:
            return False
        return result.sent > 0

    return send


def first_owner(db: Session) -> uuid.UUID | None:
    """The account that set up the instance: the only one shown instance-wide
    results (decision D2, 2026-12-05)."""
    return db.scalar(select(User.id).order_by(User.created_at, User.id).limit(1))


def latest_self_audit(db: Session, owner_id: uuid.UUID) -> AuditLogEntry | None:
    """The newest trusted self-audit record on ``owner_id``'s log."""
    return _latest_trusted(db, owner_id, (SELF_AUDIT, SELF_AUDIT_FAILED))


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
    try:
        results = run_all(settings, engine=engine, url=None)
    except Exception as exc:
        # Recorded like a failed run (#190): the owner sees it as a finding,
        # and it is retried tomorrow, not on every pass.
        logger.error("guardian self-audit error", extra={"error": type(exc).__name__})
        results = None
    if results is None:
        summary = {s.value: 0 for s in Status}
        failed, warned = [COULD_NOT_RUN], []
    else:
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


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _backup_check(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    settings: Settings,
    now: datetime,
) -> None:
    """Turn the backup cycle's status file into keyed entries on the first
    owner's log (D2): one per new cycle (``guardian.backup.ok`` or
    ``.failed``), and ``guardian.backup.stale`` at most once a day while no
    good backup is recent enough. The failed and stale entries are signals
    for the rules, so they become findings with the usual push."""
    if settings.backup_status_path is None:
        return
    unreadable = False
    try:
        status = backups.read_status(Path(settings.backup_status_path))
    except backups.UnreadableStatusError:
        status, unreadable = None, True
    with factory() as db:
        last = _latest_trusted(db, owner_id, (BACKUP_OK, BACKUP_FAILED, BACKUP_SUSPECT))
        last_stale = _latest_trusted(db, owner_id, (BACKUP_STALE,))
    entries: list[tuple[str, dict[str, Any]]] = []
    if status is not None:
        attempt = _iso(status.last_attempt)
        seen = (
            last is not None
            and isinstance(last.details, dict)
            and (last.details.get("attempt") == attempt)
        )
        if not seen:
            failed = not status.ok or status.offsite == "failed"
            suspect = status.error == "backup_suspect"
            entries.append(
                (
                    BACKUP_SUSPECT
                    if suspect
                    else (BACKUP_FAILED if failed else BACKUP_OK),
                    {
                        "attempt": attempt,
                        "error": status.error
                        or ("offsite_failed" if status.offsite == "failed" else None),
                        "offsite": status.offsite,
                        "kept": status.backups_kept,
                    },
                )
            )
    max_age = timedelta(hours=settings.backup_max_age_hours)
    if unreadable or backups.stale(status, now, max_age):
        quiet = (
            last_stale is not None
            and last_stale.ts <= now < last_stale.ts + ALERT_EVERY
        )
        if not quiet:
            reason = (
                "unreadable" if unreadable else ("none" if status is None else "old")
            )
            entries.append(
                (
                    BACKUP_STALE,
                    {
                        "reason": reason,
                        "last_success": _iso(status.last_success) if status else None,
                    },
                )
            )
    for action, details in entries:
        with factory() as db, db.begin():
            audit.append(
                db,
                owner_id=owner_id,
                actor=ACTOR,
                action=action,
                target=Ref.of("user", owner_id),
                details=details,
                now=now,
            )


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
        try:
            _backup_check(factory, first, settings, at)
        except Exception as exc:
            logger.error(
                "guardian backup check error", extra={"error": type(exc).__name__}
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


@dataclass(frozen=True)
class Tick:
    """What one :meth:`Scheduler.tick` did: ``ran``, ``not_due`` or ``busy``
    (another connection holds the monitor's lock)."""

    status: str
    results: tuple[OwnerResult, ...] = ()


class Scheduler:
    """Runs :func:`run` every ``guardian_monitor_minutes``, one process at a time."""

    def __init__(self, minutes: int) -> None:
        self._every = timedelta(minutes=minutes)
        self._last: datetime | None = None
        self.busy_streak = 0

    def due(self, now: datetime) -> bool:
        """Whether a pass is due."""
        return self._last is None or now - self._last >= self._every

    @property
    def stuck(self) -> bool:
        """The lock was held elsewhere for :data:`BUSY_LIMIT` passes in a row:
        another process is slow, or a lock leaked. Reported, never ignored."""
        return self.busy_streak >= BUSY_LIMIT

    def tick(
        self,
        factory: sessionmaker[Session],
        settings: Settings,
        notify: Notify,
        now: datetime | None = None,
    ) -> Tick:
        """Run if due and no other connection holds the lock.

        The advisory lock belongs to a database connection, so one connection
        is pinned for lock, pass and unlock; its transaction is ended right
        after locking (the connection stays checked out, so the lock stays
        with it) and isn't left open across the pass."""
        at = now or datetime.now(UTC)
        if not self.due(at):
            return Tick("not_due")
        self._last = at
        engine = factory.kw["bind"]
        with engine.connect() as conn:
            locked = bool(conn.scalar(select(func.pg_try_advisory_lock(_LOCK))))
            conn.commit()
            if not locked:
                self.busy_streak += 1
                return Tick("busy")
            self.busy_streak = 0
            try:
                return Tick("ran", tuple(run(factory, settings, notify, at)))
            finally:
                conn.execute(select(func.pg_advisory_unlock(_LOCK)))
                conn.commit()
