"""Guardian monitor rules (#143): the pure parts. The database, push and
forgery cases are in ``evals/security/cases/guardian_monitor.json``."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from jarvis_core.security.monitor import (
    ACTOR,
    Detected,
    Event,
    Kind,
    Rule,
    Severity,
    detect,
    report_week,
    rules,
)
from jarvis_core.settings import Settings

T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
SINCE = T0 - timedelta(hours=48)
BURST = Rule(
    Kind.LOGIN_FAILURES,
    frozenset({"auth.login.failed"}),
    Severity.WARNING,
    3,
    timedelta(minutes=15),
)
SINGLE = Rule(Kind.PASSKEY_ADDED, frozenset({"auth.device.add"}), Severity.INFO)


def _events(
    *minutes: int, action: str = "auth.login.failed", start: int = 1
) -> list[Event]:
    return [
        Event(start + i, T0 + timedelta(minutes=m), "system", action, {})
        for i, m in enumerate(minutes)
    ]


def test_burst_reports_the_crossing_and_grows() -> None:
    found = detect(_events(0, 1, 2, 3, 4), [BURST], SINCE)
    assert found == [Detected(Kind.LOGIN_FAILURES, Severity.WARNING, 3, 5, 5)]


def test_one_short_of_the_burst_is_nothing() -> None:
    assert detect(_events(0, 1), [BURST], SINCE) == []


def test_spread_past_the_window_is_nothing() -> None:
    assert detect(_events(0, 15, 30, 45), [BURST], SINCE) == []


def test_two_bursts_are_two_findings() -> None:
    found = detect(_events(0, 1, 2, 60, 61, 62), [BURST], SINCE)
    assert [(d.first_seq, d.count) for d in found] == [(3, 3), (6, 3)]


def test_crossing_too_close_to_the_scan_start_is_left_to_the_earlier_pass() -> None:
    """Its history may be outside the scanned range, so a rescan could move
    the crossing; the pass that saw its whole history reported it."""
    early = SINCE + timedelta(minutes=10)
    events = [
        Event(i + 1, early + timedelta(minutes=i), "system", "auth.login.failed", {})
        for i in range(3)
    ]
    assert detect(events, [BURST], SINCE) == []
    assert len(detect(events, [BURST], SINCE - timedelta(hours=1))) == 1


def test_single_events_each_count_and_old_ones_dont() -> None:
    events = _events(0, 5, action="auth.device.add")
    events.append(
        Event(9, SINCE - timedelta(minutes=1), "system", "auth.device.add", {})
    )
    found = detect(events, [SINGLE], SINCE)
    assert [d.first_seq for d in found] == [1, 2]


def test_the_monitor_ignores_its_own_entries() -> None:
    events = [Event(1, T0, ACTOR, "auth.device.add", {})]
    assert detect(events, [SINGLE], SINCE) == []


def test_default_rules_match_the_owner_decision() -> None:
    """D3 (2026-12-05): 5 failed sign-ins or step-ups in 15 minutes, 3 scope
    blocks in an hour; every recovery, new passkey, revoke, kill switch off,
    budget stop and activity-log failure."""
    by_kind = {r.kind: r for r in rules(Settings())}
    assert by_kind[Kind.LOGIN_FAILURES].threshold == 5
    assert by_kind[Kind.LOGIN_FAILURES].window == timedelta(minutes=15)
    assert by_kind[Kind.STEP_UP_FAILURES].threshold == 5
    assert by_kind[Kind.SCOPE_BLOCKS].threshold == 3
    assert by_kind[Kind.SCOPE_BLOCKS].window == timedelta(hours=1)
    singles = {k for k, r in by_kind.items() if r.threshold == 1}
    assert singles == {
        Kind.RECOVERY_USED,
        Kind.RECOVERY_FAILED,
        Kind.PASSKEY_ADDED,
        Kind.DEVICE_REVOKED,
        Kind.KILL_SWITCH_OFF,
        Kind.BUDGET_STOPPED,
        Kind.AUDIT_CHECK_FAILED,
        Kind.SELF_AUDIT_FAILED,
    }
    assert by_kind[Kind.AUDIT_CHECK_FAILED].severity is Severity.CRITICAL


def test_a_lookback_too_short_for_the_bursts_is_refused() -> None:
    """Two windows must fit in the lookback, or the burst rules would never fire."""
    with pytest.raises(ValueError, match="LOOKBACK"):
        Settings(guardian_lookback_hours=1, guardian_scope_minutes=60)
    Settings(guardian_lookback_hours=3, guardian_scope_minutes=60)  # control


def test_report_week_is_monday_morning_in_the_owners_zone() -> None:
    settings = Settings()
    ny = ZoneInfo("America/New_York")
    monday_9am_ny = datetime(2026, 12, 7, 14, 0, tzinfo=UTC)
    assert report_week(monday_9am_ny, ny, settings) == "2026-W50"
    assert report_week(monday_9am_ny, ZoneInfo("Asia/Tokyo"), settings) is None
    assert report_week(datetime(2026, 12, 7, 9, 0, tzinfo=UTC), ny, settings) is None
    assert report_week(datetime(2026, 12, 8, 14, 0, tzinfo=UTC), ny, settings) is None
