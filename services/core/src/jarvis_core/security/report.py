"""Security report (#146, ADR 0036): read-only, built by code, owner-scoped.

Everything here reads the database for the signed-in owner only and
returns ids, counts, fixed codes and timestamps: never text. Findings come
from the monitor's trusted ``guardian.finding`` entries, so a row inserted
without the audit key doesn't show up as a finding or as acknowledged.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jarvis_core import audit
from jarvis_core.db.models import (
    AuditLogEntry,
    AuthSession,
    Device,
    RecoveryCode,
    UserSettings,
)
from jarvis_core.security.monitor import (
    ACK,
    ACTOR,
    FINDING,
    first_owner,
    latest_self_audit,
    trusted,
)
from jarvis_guardian.dlp import Ref

FINDINGS_DAYS = 30
MAX_FINDINGS = 50


@dataclass(frozen=True)
class FindingView:
    """One finding as the report shows it."""

    seq: int
    ts: datetime
    kind: str
    severity: str
    count: int
    acknowledged: bool


@dataclass(frozen=True)
class SelfAuditView:
    """The instance's latest daily self-audit: counts and fixed check ids."""

    ts: datetime
    passed: int
    warned: int
    failed: int
    skipped: int
    failed_checks: list[str]
    warned_checks: list[str]


@dataclass(frozen=True)
class Report:
    """The owner's security report."""

    findings: list[FindingView]
    open_findings: int
    active_devices: int
    active_sessions: int
    recovery_codes_left: int
    audit_log_ok: bool
    audit_entries: int
    kill_switch: bool
    # Instance-wide: only for the first owner (decision D2), else None.
    self_audit: SelfAuditView | None


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _trusted_rows(
    db: Session, owner_id: uuid.UUID, actions: tuple[str, ...], since: datetime
) -> list[AuditLogEntry]:
    keys = audit.keys()
    rows = db.scalars(
        select(AuditLogEntry)
        .where(
            AuditLogEntry.owner_id == owner_id,
            AuditLogEntry.action.in_(actions),
            AuditLogEntry.ts >= since,
        )
        .order_by(AuditLogEntry.seq.desc())
    ).all()
    return [r for r in rows if trusted(r, keys)]


def findings(db: Session, owner_id: uuid.UUID, now: datetime) -> list[FindingView]:
    """The owner's findings from the last :data:`FINDINGS_DAYS`, newest first."""
    since = now - timedelta(days=FINDINGS_DAYS)
    rows = _trusted_rows(db, owner_id, (FINDING, ACK), since)
    acked = {
        _int(r.details.get("finding_seq"))
        for r in rows
        if r.action == ACK and r.actor == f"user:{owner_id}"
    }
    out: list[FindingView] = []
    for r in rows:
        if r.action != FINDING or r.actor != ACTOR:
            continue
        kind, severity = r.details.get("kind"), r.details.get("severity")
        if not isinstance(kind, str) or not isinstance(severity, str):
            continue
        out.append(
            FindingView(
                seq=r.seq,
                ts=r.ts,
                kind=kind,
                severity=severity,
                count=_int(r.details.get("count")),
                acknowledged=r.seq in acked,
            )
        )
    return out[:MAX_FINDINGS]


def is_finding(db: Session, owner_id: uuid.UUID, seq: int) -> bool:
    """Whether ``seq`` is one of this owner's trusted findings."""
    row = db.scalar(
        select(AuditLogEntry).where(
            AuditLogEntry.owner_id == owner_id,
            AuditLogEntry.seq == seq,
            AuditLogEntry.action == FINDING,
            AuditLogEntry.actor == ACTOR,
        )
    )
    return row is not None and trusted(row, audit.keys())


def acknowledge(db: Session, owner_id: uuid.UUID, seq: int, now: datetime) -> bool:
    """Record that the owner has seen finding ``seq`` (an activity-log entry
    written by code). False if it isn't one of theirs; already acknowledged
    is a no-op."""
    if not is_finding(db, owner_id, seq):
        return False
    keys = audit.keys()
    acks = db.scalars(
        select(AuditLogEntry).where(
            AuditLogEntry.owner_id == owner_id,
            AuditLogEntry.action == ACK,
            AuditLogEntry.actor == f"user:{owner_id}",
            AuditLogEntry.details["finding_seq"].as_integer() == seq,
        )
    ).all()
    if any(trusted(r, keys) for r in acks):
        return True
    audit.append(
        db,
        owner_id=owner_id,
        actor=f"user:{owner_id}",
        action=ACK,
        target=Ref.of("user", owner_id),
        details={"finding_seq": seq},
        now=now,
    )
    return True


def _checks(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str)]


def self_audit(db: Session, owner_id: uuid.UUID) -> SelfAuditView | None:
    """The latest daily self-audit, for the first owner only (D2)."""
    if first_owner(db) != owner_id:
        return None
    row = latest_self_audit(db, owner_id)
    if row is None:
        return None
    d = row.details
    return SelfAuditView(
        ts=row.ts,
        passed=_int(d.get("pass")),
        warned=_int(d.get("warn")),
        failed=_int(d.get("fail")),
        skipped=_int(d.get("skip")),
        failed_checks=_checks(d.get("failed")),
        warned_checks=_checks(d.get("warned")),
    )


# Per process: owner -> (head seq, head hash, verified at, ok, entries).
_chain_cache: dict[uuid.UUID, tuple[int, str, datetime, bool, int]] = {}
CHAIN_CACHE_FOR = timedelta(minutes=10)


def chain_status(db: Session, owner_id: uuid.UUID, now: datetime) -> tuple[bool, int]:
    """Whether the owner's chain verifies, and its length (#200). Verifying
    reads the whole chain, so a result is reused for up to
    :data:`CHAIN_CACHE_FOR` while the chain's head is unchanged; any new
    entry (or a changed head) verifies again. So for up to 10 minutes, an
    edit to, or deletion of, **any non-head row** (and an edit to the head
    row that keeps its seq and stored hash) is not shown here. The hourly job (ADR
    0015) stays the authority; this is the report's view."""
    head = db.execute(
        select(AuditLogEntry.seq, AuditLogEntry.hash)
        .where(AuditLogEntry.owner_id == owner_id)
        .order_by(AuditLogEntry.seq.desc())
        .limit(1)
    ).first()
    cached = _chain_cache.get(owner_id)
    if (
        head is not None
        and cached is not None
        and (cached[0], cached[1]) == (head[0], head[1])
        and cached[2] <= now < cached[2] + CHAIN_CACHE_FOR
    ):
        return cached[3], cached[4]
    result = audit.verify(db, owner_id)
    if head is not None:
        _chain_cache[owner_id] = (head[0], head[1], now, result.ok, result.checked)
    return result.ok, result.checked


def build(db: Session, owner_id: uuid.UUID, now: datetime) -> Report:
    """The report for ``owner_id`` (and only them)."""
    found = findings(db, owner_id, now)
    devices = db.scalar(
        select(func.count())
        .select_from(Device)
        .where(Device.owner_id == owner_id, Device.revoked_at.is_(None))
    )
    sessions = db.scalar(
        select(func.count())
        .select_from(AuthSession)
        .where(
            AuthSession.owner_id == owner_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
        )
    )
    codes = db.scalar(
        select(func.count())
        .select_from(RecoveryCode)
        .where(RecoveryCode.owner_id == owner_id, RecoveryCode.used_at.is_(None))
    )
    kill = db.scalar(
        select(UserSettings.kill_switch).where(UserSettings.owner_id == owner_id)
    )
    ok, entries = chain_status(db, owner_id, now)
    return Report(
        findings=found,
        open_findings=sum(1 for f in found if not f.acknowledged),
        active_devices=devices or 0,
        active_sessions=sessions or 0,
        recovery_codes_left=codes or 0,
        audit_log_ok=ok,
        audit_entries=entries,
        # No settings row means the gate treats the switch as on.
        kill_switch=True if kill is None else bool(kill),
        self_audit=self_audit(db, owner_id),
    )
