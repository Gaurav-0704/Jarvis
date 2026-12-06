"""The backup status reader (#150): strict, and never echoes file text."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from jarvis_core.security.backups import UnreadableStatusError, read_status, stale

GOOD: dict[str, Any] = {
    "version": 1,
    "last_attempt": "2026-12-06T03:00:00Z",
    "ok": True,
    "error": None,
    "last_success": "2026-12-06T03:00:00Z",
    "offsite": "ok",
    "last_offsite_success": "2026-12-06T03:00:00Z",
    "keep_days": 7,
    "backups_kept": 7,
}


def _write(tmp: Path, body: object) -> Path:
    path = tmp / "status.json"
    path.write_text(body if isinstance(body, str) else json.dumps(body), "utf-8")
    return path


def test_a_good_status_reads(tmp_path: Path) -> None:
    status = read_status(_write(tmp_path, GOOD))
    assert status is not None
    assert status.ok and status.offsite == "ok" and status.backups_kept == 7
    assert status.last_success == datetime(2026, 12, 6, 3, 0, tzinfo=UTC)


def test_no_file_is_none(tmp_path: Path) -> None:
    assert read_status(tmp_path / "missing.json") is None


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"error": "/home/owner/.jarvis is full"},  # free text, not a fixed code
        {"offsite": "s3://bucket"},
        {"ok": "yes"},
        {"backups_kept": -1},
        {"backups_kept": True},
        {"last_attempt": "yesterday"},
        {"last_success": "2026-12-06 03:00"},
    ],
)
def test_anything_else_is_unreadable(tmp_path: Path, change: dict[str, Any]) -> None:
    with pytest.raises(UnreadableStatusError):
        read_status(_write(tmp_path, {**GOOD, **change}))


@pytest.mark.parametrize("body", ["not json", "[]", "x" * 5000])
def test_garbage_is_unreadable(tmp_path: Path, body: str) -> None:
    with pytest.raises(UnreadableStatusError):
        read_status(_write(tmp_path, body))


def test_stale() -> None:
    status = read_status_from(GOOD)
    at = datetime(2026, 12, 6, 3, 0, tzinfo=UTC)
    assert not stale(status, at + timedelta(hours=35), timedelta(hours=36))
    assert stale(status, at + timedelta(hours=37), timedelta(hours=36))
    assert stale(None, at, timedelta(hours=36))
    assert stale(
        read_status_from({**GOOD, "last_success": None}), at, timedelta(hours=36)
    )


def read_status_from(body: dict[str, Any]) -> Any:
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        return read_status(_write(Path(d), body))


def test_a_success_time_in_the_future_is_stale() -> None:
    """A wrong clock or a leftover test override must not keep 'fresh' forever."""
    at = datetime(2026, 12, 6, 3, 0, tzinfo=UTC)
    future = read_status_from({**GOOD, "last_success": "2026-12-07T03:00:00Z"})
    assert stale(future, at, timedelta(hours=36))
    near = read_status_from({**GOOD, "last_success": "2026-12-06T03:05:00Z"})
    assert not stale(near, at, timedelta(hours=36))  # control: clock slack
