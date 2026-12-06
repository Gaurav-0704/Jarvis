"""Guardian monitor rules (#143): the pure parts. The database, push and
forgery cases are in ``evals/security/cases/guardian_monitor.json``."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from jarvis_core.security import monitor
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
        Kind.EMERGENCY_CALL_BLOCKED,  # Phase 8 (ADR 0038)
        Kind.BACKUP_FAILED,  # ADR 0037, from the backup cycle's status
        Kind.BACKUP_STALE,
        Kind.BACKUP_SUSPECT,
    }
    assert by_kind[Kind.AUDIT_CHECK_FAILED].severity is Severity.CRITICAL
    assert by_kind[Kind.EMERGENCY_CALL_BLOCKED].severity is Severity.WARNING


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


# --- the scheduler's lock (one pass at a time) ------------------------------


def _lock_free(engine: Engine) -> bool:
    """Whether a separate connection, outside the pool the scheduler used, can
    take the monitor's lock (and give it back)."""
    other = create_engine(engine.url, poolclass=NullPool)
    with other.connect() as conn:
        got = bool(conn.scalar(select(func.pg_try_advisory_lock(monitor._LOCK))))
        if got:
            conn.scalar(select(func.pg_advisory_unlock(monitor._LOCK)))
        conn.commit()
    other.dispose()
    return got


def test_a_pass_releases_the_lock(
    migrated_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    passes: list[datetime] = []

    def fake_run(*args: object) -> list[monitor.OwnerResult]:
        passes.append(datetime.now(UTC))
        return []

    monkeypatch.setattr(monitor, "run", fake_run)
    scheduler = monitor.Scheduler(minutes=5)
    factory = sessionmaker(migrated_engine)
    for i in range(3):
        tick = scheduler.tick(
            factory, Settings(), lambda *a: True, T0 + timedelta(minutes=5 * i)
        )
        assert tick.status == "ran"
        assert _lock_free(migrated_engine), "the lock leaked"
    assert len(passes) == 3
    # Not due yet: nothing runs, and it says so.
    assert (
        scheduler.tick(
            factory, Settings(), lambda *a: True, T0 + timedelta(minutes=11)
        ).status
        == "not_due"
    )


def test_a_held_lock_is_reported_not_counted_as_a_pass(
    migrated_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(monitor, "run", lambda *a: [])
    scheduler = monitor.Scheduler(minutes=5)
    factory = sessionmaker(migrated_engine)
    with migrated_engine.connect() as holder:
        assert holder.scalar(select(func.pg_try_advisory_lock(monitor._LOCK)))
        holder.commit()
        for i in range(monitor.BUSY_LIMIT):
            tick = scheduler.tick(
                factory, Settings(), lambda *a: True, T0 + timedelta(minutes=5 * i)
            )
            assert tick.status == "busy"
        assert scheduler.stuck
        holder.scalar(select(func.pg_advisory_unlock(monitor._LOCK)))
        holder.commit()
    # Control: once the holder lets go, the next pass runs and the streak resets.
    tick = scheduler.tick(factory, Settings(), lambda *a: True, T0 + timedelta(hours=1))
    assert tick.status == "ran"
    assert not scheduler.stuck


def test_the_app_tick_fails_while_the_lock_is_stuck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from jarvis_core import app as app_module

    class Stuck:
        stuck = True

        def tick(self, *_: object) -> monitor.Tick:
            # The job loop ticks every 30 s; the monitor is due every 5 min,
            # so most ticks in between are "not due".
            return monitor.Tick("not_due")

    fake = SimpleNamespace(
        state=SimpleNamespace(
            session_factory=None, settings=Settings(), guardian_monitor=Stuck()
        )
    )
    assert app_module._monitor_tick(fake) is False  # type: ignore[arg-type]
    Stuck.stuck = False  # control: not stuck (one busy pass, another replica)
    assert app_module._monitor_tick(fake) is True  # type: ignore[arg-type]


def test_a_burst_that_keeps_growing_stays_one_finding() -> None:
    """#191: a rescan after more failures reports the same crossing, so the
    finding (kind, first seq) is the same and isn't raised twice."""
    first_pass = detect(_events(0, 1, 2), [BURST], SINCE)
    later_pass = detect(_events(0, 1, 2, 3, 4, 5, 6), [BURST], SINCE)
    assert [d.first_seq for d in first_pass] == [d.first_seq for d in later_pass] == [3]
    assert later_pass[0].count == 7  # every failure in the burst


def test_the_report_reuses_a_recent_chain_check_until_the_head_moves(
    migrated_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#200: verifying the whole chain on every report request is avoided."""
    import uuid

    from sqlalchemy.orm import Session

    from jarvis_core import audit
    from jarvis_core.security import report
    from jarvis_guardian.dlp import Ref

    owner = uuid.uuid4()

    def write() -> None:
        with Session(migrated_engine) as db, db.begin():
            audit.append(
                db,
                owner_id=owner,
                actor="system",
                action="test.entry",
                target=Ref.of("user", owner),
            )

    write()
    calls: list[int] = []
    real = audit.verify

    def counting(*args: object, **kwargs: object) -> object:
        calls.append(1)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(audit, "verify", counting)
    with Session(migrated_engine) as db:
        assert report.chain_status(db, owner, T0) == (True, 1)
        assert report.chain_status(db, owner, T0 + timedelta(minutes=1)) == (True, 1)
        assert len(calls) == 1  # reused: the head didn't move
    write()
    with Session(migrated_engine) as db:
        assert report.chain_status(db, owner, T0 + timedelta(minutes=2)) == (True, 2)
        assert len(calls) == 2  # a new entry: verified again
        report.chain_status(db, owner, T0 + timedelta(minutes=20))
        assert len(calls) == 3  # too old: verified again


def test_the_cached_check_misses_a_non_head_edit_until_it_expires(
    migrated_engine: Engine,
) -> None:
    """Pins the documented limit of #200: an edit to a non-head row keeps the
    cached "verified" for up to 10 minutes; after that it shows."""
    import uuid

    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from jarvis_core import audit
    from jarvis_core.security import report
    from jarvis_guardian.dlp import Ref

    owner = uuid.uuid4()
    for _ in range(3):
        with Session(migrated_engine) as db, db.begin():
            audit.append(
                db,
                owner_id=owner,
                actor="system",
                action="test.entry",
                target=Ref.of("user", owner),
            )
    with Session(migrated_engine) as db:
        assert report.chain_status(db, owner, T0) == (True, 3)
    with migrated_engine.begin() as conn:  # as a database superuser could
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(
            text("UPDATE audit_log SET action = 'x' WHERE owner_id = :o AND seq = 1"),
            {"o": owner},
        )
    with Session(migrated_engine) as db:
        assert report.chain_status(db, owner, T0 + timedelta(minutes=5)) == (True, 3)
        ok, _ = report.chain_status(db, owner, T0 + timedelta(minutes=11))
    assert ok is False
