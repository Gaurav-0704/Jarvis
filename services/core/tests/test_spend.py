"""Spend guard (#49): caps, holds, settle/release, alerts, isolation, API."""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from signing_client import SigningTestClient as TestClient
from softauthn import issue_session
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents.fake import FakeProvider
from jarvis_agents.gateway import (
    BudgetExceededError,
    Gateway,
    Message,
    ModelRequest,
)
from jarvis_agents.pricing import Usage
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels
from jarvis_core.db.models import (
    AuditLogEntry,
    Device,
    LlmBudgetAlert,
    LlmUsage,
    User,
    UserSettings,
)
from jarvis_core.llm.spend import DbSpendGuard, Limits, period_starts
from jarvis_core.push.service import Kind
from jarvis_core.settings import Settings

NOW = datetime(2026, 11, 23, 15, 0, tzinfo=UTC)
D = Decimal


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def factory(migrated_engine: Engine) -> Iterator[sessionmaker[Session]]:
    with migrated_engine.begin() as conn:
        conn.execute(text("DELETE FROM llm_budget_alerts"))
        conn.execute(text("DELETE FROM llm_usage"))
    yield sessionmaker(bind=migrated_engine, expire_on_commit=False)


def _new_owner(factory: sessionmaker[Session]) -> uuid.UUID:
    with factory() as db, db.begin():
        uid = uuid.uuid4()
        db.add(User(id=uid, owner_id=uid, display_name="Owner"))
    return uid


@pytest.fixture
def owner(factory: sessionmaker[Session]) -> uuid.UUID:
    return _new_owner(factory)


class Pushes:
    def __init__(self) -> None:
        self.sent: list[tuple[uuid.UUID, Kind]] = []

    def __call__(
        self, db: Session, owner_id: uuid.UUID, kind: Kind, now: datetime
    ) -> None:
        self.sent.append((owner_id, kind))


def _guard(
    factory: sessionmaker[Session],
    daily: str = "5",
    monthly: str = "20",
    clock: Clock | None = None,
    pushes: Pushes | None = None,
) -> DbSpendGuard:
    return DbSpendGuard(
        factory,
        Limits(daily_usd=D(daily), monthly_usd=D(monthly)),
        pushes or Pushes(),
        clock or Clock(),
    )


def _rows(factory: sessionmaker[Session], owner: uuid.UUID) -> list[LlmUsage]:
    with factory() as db:
        return list(
            db.scalars(select(LlmUsage).where(LlmUsage.owner_id == owner)).all()
        )


def _spent(guard: DbSpendGuard, owner: uuid.UUID) -> tuple[Decimal, Decimal]:
    day, month = guard.summary(owner)
    return day.spent_usd, month.spent_usd


# --- reserve / settle / release ------------------------------------------------


def test_reserve_then_settle_records_actual_cost(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    guard = _guard(factory)
    hold = guard.reserve_sync(owner, Role.CEO, "claude-opus-5-5", D("0.50"))
    assert _spent(guard, owner) == (D("0.5"), D("0.5"))  # the hold counts
    usage = Usage(input_tokens=1000, cache_read_tokens=200, output_tokens=300)
    guard.settle_sync(hold, usage, D("0.0102"))
    (row,) = _rows(factory, owner)
    assert row.status == "settled"
    assert row.role == "ceo"
    assert row.model == "claude-opus-5-5"
    assert row.cost_usd == D("0.0102")
    assert row.reserved_usd == D("0.5")
    assert (row.input_tokens, row.cache_read_tokens, row.output_tokens) == (
        1000,
        200,
        300,
    )
    assert _spent(guard, owner) == (D("0.0102"), D("0.0102"))


def test_release_frees_the_hold(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    guard = _guard(factory)
    hold = guard.reserve_sync(owner, Role.ROUTER, "claude-sonnet-5-5", D("1"))
    guard.release_sync(hold)
    assert _spent(guard, owner) == (D(0), D(0))
    assert _rows(factory, owner)[0].status == "released"


def test_a_reservation_closes_only_once(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    guard = _guard(factory)
    hold = guard.reserve_sync(owner, Role.ROUTER, "claude-sonnet-5-5", D("1"))
    guard.release_sync(hold)
    with pytest.raises(RuntimeError, match="already closed"):
        guard.settle_sync(hold, Usage(), D("1"))


def test_negative_reservation_rejected(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    with pytest.raises(ValueError, match="negative"):
        _guard(factory).reserve_sync(owner, Role.ROUTER, "m", D("-1"))


# --- caps ------------------------------------------------------------------------


def test_daily_cap_refuses(factory: sessionmaker[Session], owner: uuid.UUID) -> None:
    guard = _guard(factory, daily="1", monthly="20")
    guard.reserve_sync(owner, Role.CEO, "m", D("0.6"))
    with pytest.raises(BudgetExceededError, match="day"):
        guard.reserve_sync(owner, Role.CEO, "m", D("0.5"))
    # Exactly reaching the cap is allowed.
    guard.reserve_sync(owner, Role.CEO, "m", D("0.4"))


def test_monthly_cap_refuses_across_days(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    clock = Clock(NOW.replace(day=2))
    guard = _guard(factory, daily="5", monthly="6", clock=clock)
    hold = guard.reserve_sync(owner, Role.CEO, "m", D("4"))
    guard.settle_sync(hold, Usage(), D("4"))
    clock.now = NOW  # later in the same month: day spend is 0, month is 4
    with pytest.raises(BudgetExceededError, match="month"):
        guard.reserve_sync(owner, Role.CEO, "m", D("2.5"))


def test_periods_reset(factory: sessionmaker[Session], owner: uuid.UUID) -> None:
    clock = Clock(NOW)
    guard = _guard(factory, daily="1", monthly="1", clock=clock)
    hold = guard.reserve_sync(owner, Role.CEO, "m", D("1"))
    guard.settle_sync(hold, Usage(), D("1"))
    with pytest.raises(BudgetExceededError):
        guard.reserve_sync(owner, Role.CEO, "m", D("0.01"))
    # 00:00:01 on Dec 1 in the owner's zone (the default, New York).
    clock.now = datetime(2026, 12, 1, 5, 0, 1, tzinfo=UTC)
    # Rows are timestamped by the database, so move the old one back instead.
    with factory() as db, db.begin():
        db.execute(
            text("UPDATE llm_usage SET created_at = :t WHERE owner_id = :o"),
            {"t": NOW, "o": owner},
        )
    guard.reserve_sync(owner, Role.CEO, "m", D("0.5"))


def test_zero_budget_refuses_everything(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    with pytest.raises(BudgetExceededError):
        _guard(factory, daily="0").reserve_sync(owner, Role.ROUTER, "m", D("0.000001"))


def test_owners_have_separate_budgets(factory: sessionmaker[Session]) -> None:
    a, b = _new_owner(factory), _new_owner(factory)
    guard = _guard(factory, daily="1")
    guard.reserve_sync(a, Role.CEO, "m", D("1"))
    with pytest.raises(BudgetExceededError):
        guard.reserve_sync(a, Role.CEO, "m", D("0.01"))
    guard.reserve_sync(b, Role.CEO, "m", D("1"))  # B is unaffected


def test_concurrent_reservations_cannot_overshoot(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    guard = _guard(factory, daily="1", monthly="1")
    ok: list[bool] = []
    lock = threading.Lock()
    barrier = threading.Barrier(12)

    def worker() -> None:
        barrier.wait()
        try:
            guard.reserve_sync(owner, Role.ROUTER, "m", D("0.25"))
            result = True
        except BudgetExceededError:
            result = False
        with lock:
            ok.append(result)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert ok.count(True) == 4
    assert _spent(guard, owner)[0] == D("1")


# --- alerts ------------------------------------------------------------------------


def _audit(factory: sessionmaker[Session], owner: uuid.UUID) -> list[AuditLogEntry]:
    with factory() as db:
        return list(
            db.scalars(
                select(AuditLogEntry)
                .where(AuditLogEntry.owner_id == owner)
                .order_by(AuditLogEntry.seq)
            ).all()
        )


def test_stop_alert_sent_once_per_period_and_audited(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    pushes = Pushes()
    guard = _guard(factory, daily="1", monthly="20", pushes=pushes)
    for _ in range(3):
        with pytest.raises(BudgetExceededError):
            guard.reserve_sync(owner, Role.CEO, "m", D("2"))
    assert pushes.sent == [(owner, Kind.BUDGET_STOPPED)]
    entries = [e for e in _audit(factory, owner) if e.action == "llm.budget_stop"]
    assert len(entries) == 1
    assert entries[0].actor == "system:spend_guard"
    assert entries[0].target == "day"
    assert entries[0].details["limit_usd"] == "1"
    with factory() as db:
        alerts = db.scalars(
            select(LlmBudgetAlert).where(LlmBudgetAlert.owner_id == owner)
        ).all()
    assert [(a.period, a.level) for a in alerts] == [("day", "stop")]


def test_warning_at_80_percent_once(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    pushes = Pushes()
    guard = _guard(factory, daily="1", monthly="100", pushes=pushes)
    hold = guard.reserve_sync(owner, Role.CEO, "m", D("0.5"))
    guard.settle_sync(hold, Usage(), D("0.79"))
    assert pushes.sent == []
    for _ in range(2):
        hold = guard.reserve_sync(owner, Role.CEO, "m", D("0.05"))
        guard.settle_sync(hold, Usage(), D("0.01"))
    assert pushes.sent == [(owner, Kind.BUDGET_WARNING)]
    actions = [e.action for e in _audit(factory, owner)]
    assert actions.count("llm.budget_warning") == 1


def test_failing_push_does_not_change_the_refusal(
    factory: sessionmaker[Session], owner: uuid.UUID, app_settings: Settings
) -> None:
    from jarvis_core.llm.spend import push_notifier

    # No VAPID key configured: the notifier must skip quietly.
    guard = DbSpendGuard(
        factory, Limits(D(0), D(0)), push_notifier(app_settings), Clock()
    )
    with pytest.raises(BudgetExceededError):
        guard.reserve_sync(owner, Role.CEO, "m", D("1"))


# --- with the gateway ----------------------------------------------------------------


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _request(owner: uuid.UUID) -> ModelRequest:
    return ModelRequest(
        owner_id=owner,
        role=Role.ROUTER,
        system="s",
        messages=[Message(role="user", content="plan my day")],
        max_tokens=200,
    )


@pytest.mark.anyio
async def test_gateway_records_cost_in_the_ledger(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    guard = _guard(factory)
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), FakeProvider(), guard)
    resp = await gw.complete(_request(owner))
    (row,) = _rows(factory, owner)
    assert row.status == "settled"
    assert row.cost_usd == resp.cost_usd
    assert row.output_tokens == resp.usage.output_tokens


@pytest.mark.anyio
async def test_gateway_makes_no_call_over_budget(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    provider = FakeProvider()
    gw = Gateway(
        RoleModels(models=DEFAULT_MODELS), provider, _guard(factory, daily="0")
    )
    with pytest.raises(BudgetExceededError):
        await gw.complete(_request(owner))
    assert provider.calls == []
    assert _rows(factory, owner) == []


@pytest.mark.anyio
async def test_database_failure_means_no_call(owner: uuid.UUID) -> None:
    from sqlalchemy import create_engine

    broken = sessionmaker(
        bind=create_engine("postgresql+psycopg://nobody@127.0.0.1:1/none")
    )
    provider = FakeProvider()
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), provider, _guard(broken))
    with pytest.raises(OperationalError):  # the guard's DB call, nothing else
        await gw.complete(_request(owner))
    assert provider.calls == []


# --- API ------------------------------------------------------------------------


def _session_for(
    engine: Engine, settings: Settings, owner: uuid.UUID
) -> dict[str, str]:
    with Session(engine) as db, db.begin():
        device = Device(
            owner_id=owner, name="d", credential_id=os.urandom(16), public_key=b"k"
        )
        db.add(device)
        db.flush()
        token = issue_session(db, settings, device).token
    return {"Authorization": f"Bearer {token}"}


def test_spend_api_shows_only_own_spend(
    client: TestClient,
    migrated_engine: Engine,
    app_settings: Settings,
    factory: sessionmaker[Session],
) -> None:
    a, b = _new_owner(factory), _new_owner(factory)
    guard = _guard(factory, clock=Clock(datetime.now(UTC)))
    hold = guard.reserve_sync(a, Role.CEO, "m", D("0.3"))
    guard.settle_sync(hold, Usage(), D("0.25"))

    r = client.get("/llm/spend", headers=_session_for(migrated_engine, app_settings, a))
    assert r.status_code == 200
    body: dict[str, Any] = r.json()
    assert body["day"]["spent_usd"] == "0.250000"
    assert body["day"]["limit_usd"] == "5"
    assert body["month"]["limit_usd"] == "20"
    assert D(body["month"]["remaining_usd"]) == D("19.75")

    r = client.get("/llm/spend", headers=_session_for(migrated_engine, app_settings, b))
    assert r.json()["day"]["spent_usd"] == "0"


def test_spend_api_requires_auth(client: TestClient) -> None:
    assert client.get("/llm/spend").status_code == 401


def test_period_starts_in_a_zone() -> None:
    ny = ZoneInfo("America/New_York")
    # 01:30 UTC on Dec 1 is still Nov 30 in New York.
    day, month = period_starts(datetime(2026, 12, 1, 1, 30, tzinfo=UTC), ny)
    assert day == datetime(2026, 11, 30, tzinfo=ny)
    assert month == datetime(2026, 11, 1, tzinfo=ny)
    assert month.utcoffset() == timedelta(hours=-4)  # Nov 1 was still EDT
    utc_day, _ = period_starts(datetime(2026, 12, 1, 1, 30, tzinfo=UTC))
    assert utc_day == datetime(2026, 12, 1, tzinfo=UTC)


def _utc(day: int, hour: int) -> datetime:
    return datetime(2026, 11, day, hour, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("spent_at", "checked_at", "counted"),
    [
        # 18:00 and 20:00 on Nov 24 in New York: the same local day, though
        # UTC has moved to Nov 25.
        (_utc(24, 23), _utc(25, 1), True),
        # 22:00 Nov 24 and 01:00 Nov 25 in New York: a new local day, though
        # it is still Nov 25 in UTC for both.
        (_utc(25, 3), _utc(25, 6), False),
    ],
)
def test_the_daily_cap_counts_the_owner_day(
    factory: sessionmaker[Session],
    spent_at: datetime,
    checked_at: datetime,
    counted: bool,
) -> None:
    owner = _new_owner(factory)
    with factory() as db, db.begin():
        db.add(UserSettings(owner_id=owner, time_zone="America/New_York"))
    clock = Clock(spent_at)
    guard = _guard(factory, daily="1", clock=clock)
    hold = guard.reserve_sync(owner, Role.ROUTER, "m", D("0.60"))
    guard.settle_sync(hold, Usage(), D("0.60"))
    with factory() as db, db.begin():  # rows carry the database clock
        db.execute(
            text("UPDATE llm_usage SET created_at = :t WHERE owner_id = :o"),
            {"t": spent_at, "o": owner},
        )
    clock.now = checked_at
    day, month = guard.summary(owner)
    assert (day.spent_usd == D("0.60")) is counted
    assert month.spent_usd == D("0.60")  # same local month either way


# --- review of #198 (#208): the Board's envelope -------------------------------------


def test_release_of_a_closed_hold_is_ignored(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    """A release runs in ``finally``: it must never hide the real way out."""
    guard = _guard(factory)
    hold = guard.reserve_sync(owner, Role.BOARD, "m", D("1"))
    guard.release_sync(hold)
    guard.release_sync(hold)  # no RuntimeError
    assert _rows(factory, owner)[0].status == "released"


def test_the_orphan_sweep_waits_for_the_longest_live_hold(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    from jarvis_core.llm.spend import ORPHAN_AFTER, settle_orphaned_holds

    assert timedelta(minutes=15) < ORPHAN_AFTER  # a Board envelope's life
    guard = _guard(factory)
    hold = guard.reserve_sync(owner, Role.BOARD, "m", D("1"))
    with factory() as db, db.begin():
        db.execute(
            text(
                "UPDATE llm_usage SET created_at = now() - interval '20 minutes' "
                "WHERE id = :i"
            ),
            {"i": hold.id},
        )
    assert settle_orphaned_holds(factory) == 0  # a live Board may still hold it
    with factory() as db, db.begin():
        db.execute(
            text(
                "UPDATE llm_usage SET created_at = now() - interval '31 minutes' "
                "WHERE id = :i"
            ),
            {"i": hold.id},
        )
    assert settle_orphaned_holds(factory) == 1  # control
    guard.release_sync(hold)  # and the Board's release then does nothing


def test_an_envelope_made_yesterday_does_not_lift_todays_cap(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    """Midnight rollover: a draw from yesterday's envelope is new money
    today, so today's cap still holds."""
    clock = Clock(NOW)
    guard = _guard(factory, daily="1", monthly="10", clock=clock)
    envelope = guard.reserve_sync(owner, Role.BOARD, "m", D("1"))
    with factory() as db, db.begin():
        db.execute(
            text("UPDATE llm_usage SET created_at = :t WHERE id = :i"),
            {"t": NOW, "i": envelope.id},
        )
    # 01:00 the next day in the owner's zone (New York).
    clock.now = datetime(2026, 11, 24, 6, 0, tzinfo=UTC)
    guard.reserve_sync(owner, Role.BOARD, "m", D("0.6"), within=envelope)
    with pytest.raises(BudgetExceededError):
        # Today: 0.6 spent + 0.6 new > 1, whatever is left in the envelope.
        guard.reserve_sync(owner, Role.BOARD, "m", D("0.6"), within=envelope)


def test_a_same_day_envelope_still_covers_its_draws(
    factory: sessionmaker[Session], owner: uuid.UUID
) -> None:
    """Control: within the day the envelope was made, draws are not new."""
    guard = _guard(factory, daily="1", monthly="10", clock=Clock(NOW))
    envelope = guard.reserve_sync(owner, Role.BOARD, "m", D("0.9"))
    with factory() as db, db.begin():
        db.execute(
            text("UPDATE llm_usage SET created_at = :t WHERE id = :i"),
            {"t": NOW, "i": envelope.id},
        )
    for _ in range(3):
        guard.reserve_sync(owner, Role.BOARD, "m", D("0.3"), within=envelope)
