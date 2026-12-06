"""Security report routes (#146): read-only, plus acknowledging a finding.

``GET /security/report`` is the signed-in owner's report. ``POST
/security/findings/{seq}/ack`` records that they have seen one of their
findings; another owner's finding (or any other seq) is a 404. Nothing
here changes sessions, devices, settings or the kill switch: the Guardian
observes and tells (ADR 0036).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path as FsPath

from fastapi import APIRouter, Depends, HTTPException, Path, Response, status
from pydantic import BaseModel

from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.llm.spend import Limits, current_spend
from jarvis_core.security import backups, monitor, report
from jarvis_core.settings import Settings

router = APIRouter(prefix="/security", dependencies=[Depends(require_principal)])


class FindingOut(BaseModel):
    """One finding: a fixed kind and severity, counts and ids only."""

    seq: int
    ts: datetime
    kind: str
    severity: str
    count: int
    acknowledged: bool


class SelfAuditOut(BaseModel):
    """The instance's latest daily self-audit (first owner only)."""

    ts: datetime
    passed: int
    warned: int
    failed: int
    skipped: int
    failed_checks: list[str]
    warned_checks: list[str]


class BackupOut(BaseModel):
    """The last backup cycle (#150; first owner only). Times and codes."""

    readable: bool
    last_attempt: datetime | None
    ok: bool | None
    error: str | None
    last_success: datetime | None
    offsite: str | None
    last_offsite_success: datetime | None
    kept: int | None
    stale: bool


def _backup(db: DbSession, owner_id: object, settings: Settings) -> BackupOut | None:
    """None when backups aren't set up here, or for anyone but the first
    owner (instance-wide results, decision D2)."""
    if settings.backup_status_path is None or monitor.first_owner(db) != owner_id:
        return None
    now = datetime.now(UTC)
    max_age = timedelta(hours=settings.backup_max_age_hours)
    try:
        s = backups.read_status(FsPath(settings.backup_status_path))
    except backups.UnreadableStatusError:
        return BackupOut(
            readable=False,
            last_attempt=None,
            ok=None,
            error=None,
            last_success=None,
            offsite=None,
            last_offsite_success=None,
            kept=None,
            stale=True,
        )
    if s is None:
        return BackupOut(
            readable=True,
            last_attempt=None,
            ok=None,
            error=None,
            last_success=None,
            offsite=None,
            last_offsite_success=None,
            kept=None,
            stale=True,
        )
    return BackupOut(
        readable=True,
        last_attempt=s.last_attempt,
        ok=s.ok,
        error=s.error,
        last_success=s.last_success,
        offsite=s.offsite,
        last_offsite_success=s.last_offsite_success,
        kept=s.backups_kept,
        stale=backups.stale(s, now, max_age),
    )


class ReportOut(BaseModel):
    """The owner's security report."""

    findings: list[FindingOut]
    open_findings: int
    active_devices: int
    active_sessions: int
    recovery_codes_left: int
    audit_log_ok: bool
    audit_entries: int
    kill_switch: bool
    self_audit: SelfAuditOut | None
    # Model spend against the caps, as decimal strings in USD (owner's days).
    spent_today_usd: str
    daily_limit_usd: str
    spent_this_month_usd: str
    monthly_limit_usd: str
    backup: BackupOut | None


@router.get("/report")
def get_report(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> ReportOut:
    """The signed-in owner's security report."""
    now = datetime.now(UTC)
    r = report.build(db, principal.user_id, now)
    day, month = current_spend(
        db, principal.user_id, Limits.from_settings(settings), now
    )
    return ReportOut(
        findings=[FindingOut(**vars(f)) for f in r.findings],
        open_findings=r.open_findings,
        active_devices=r.active_devices,
        active_sessions=r.active_sessions,
        recovery_codes_left=r.recovery_codes_left,
        audit_log_ok=r.audit_log_ok,
        audit_entries=r.audit_entries,
        kill_switch=r.kill_switch,
        self_audit=SelfAuditOut(**vars(r.self_audit)) if r.self_audit else None,
        spent_today_usd=str(day.spent_usd),
        daily_limit_usd=str(day.limit_usd),
        spent_this_month_usd=str(month.spent_usd),
        monthly_limit_usd=str(month.limit_usd),
        backup=_backup(db, principal.user_id, settings),
    )


@router.post("/findings/{seq}/ack", status_code=status.HTTP_204_NO_CONTENT)
def acknowledge(
    principal: CurrentPrincipal,
    db: DbSession,
    seq: int = Path(ge=1, le=2**62),
) -> Response:
    """Mark one of the owner's findings as seen."""
    if not report.acknowledge(db, principal.user_id, seq, datetime.now(UTC)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
