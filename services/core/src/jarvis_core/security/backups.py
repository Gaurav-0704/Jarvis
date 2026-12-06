"""Backup status (#150, ADR 0037): what the last backup cycle reported.

``infra/laptop/backup-cycle.sh`` runs on the laptop host (not in the core)
and writes ``status.json`` into the backup folder, which the core mounts
read-only. The file is read strictly: a known version, known keys, ISO times,
and codes from fixed lists. Anything else is "unreadable", never echoed: no
path, message or other text from the file reaches the audit log, a push or
the app.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

MAX_BYTES = 4096
ERRORS = frozenset({"backup_failed", "backup_incomplete", "backup_suspect"})
OFFSITE = frozenset({"off", "ok", "failed"})


@dataclass(frozen=True)
class BackupStatus:
    """The last cycle: when it ran, whether it worked, the off-site copy."""

    last_attempt: datetime
    ok: bool
    error: str | None
    last_success: datetime | None
    offsite: str
    last_offsite_success: datetime | None
    backups_kept: int


class UnreadableStatusError(Exception):
    """The status file exists but isn't one ``backup-cycle.sh`` wrote."""


def _time(value: object, *, optional: bool = False) -> datetime | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.endswith("Z") or len(value) != 20:
        raise UnreadableStatusError
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        raise UnreadableStatusError from None


def read_status(path: Path) -> BackupStatus | None:
    """The status, or None if no cycle has written one yet. Raises
    :class:`UnreadableStatusError` for anything else."""
    try:
        with path.open("rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError:
        raise UnreadableStatusError from None
    if len(raw) > MAX_BYTES:
        raise UnreadableStatusError
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise UnreadableStatusError from None
    if not isinstance(data, dict) or data.get("version") != 1:
        raise UnreadableStatusError
    ok, error, offsite, kept = (
        data.get("ok"),
        data.get("error"),
        data.get("offsite"),
        data.get("backups_kept"),
    )
    if not isinstance(ok, bool) or offsite not in OFFSITE:
        raise UnreadableStatusError
    if error is not None and error not in ERRORS:
        raise UnreadableStatusError
    if not isinstance(kept, int) or isinstance(kept, bool) or kept < 0:
        raise UnreadableStatusError
    attempt = _time(data.get("last_attempt"))
    assert attempt is not None  # noqa: S101 - _time raises otherwise
    return BackupStatus(
        last_attempt=attempt,
        ok=ok,
        error=error,
        last_success=_time(data.get("last_success"), optional=True),
        offsite=str(offsite),
        last_offsite_success=_time(data.get("last_offsite_success"), optional=True),
        backups_kept=kept,
    )


CLOCK_SLACK = timedelta(minutes=10)


def stale(status: BackupStatus | None, now: datetime, max_age: timedelta) -> bool:
    """No good backup within ``max_age`` (or none at all). A success time in
    the future (a wrong clock, a test override left set) can't be trusted,
    so it counts as stale too."""
    if status is None or status.last_success is None:
        return True
    if status.last_success > now + CLOCK_SLACK:
        return True
    return now - status.last_success > max_age
