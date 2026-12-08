"""The spend guard: model budgets enforced in code, failing closed (#49).

How it works:

* Before a model call, the gateway asks :meth:`DbSpendGuard.reserve` to hold
  the call's worst-case cost. Under a per-owner advisory lock, the guard
  adds up today's and this month's spend (settled costs plus open holds) and
  refuses with :class:`BudgetExceededError` if the hold would pass either
  cap. Concurrent calls for one owner are serialised, so they can't
  overshoot together.
* After the call, :meth:`settle` replaces the hold with the actual cost, or
  :meth:`release` drops it when the provider certainly didn't bill.
* Any database error propagates, so the call never happens (fail closed).
* The first refusal in a period, and the first time spend reaches 80% of a
  cap, each send one fixed push notification and write one audit entry.

Days and months are counted in the owner's time zone (``owner_zone``,
default ``America/New_York``; ADR 0010).
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from decimal import Decimal

import anyio.to_thread
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents.gateway import BudgetExceededError, Gateway
from jarvis_agents.pricing import Usage
from jarvis_agents.roles import Role
from jarvis_core import audit
from jarvis_core.db.locks import lock_owner
from jarvis_core.db.models import LlmBudgetAlert, LlmUsage
from jarvis_core.owner_time import owner_zone
from jarvis_core.push import service as push
from jarvis_core.settings import Settings

logger = logging.getLogger(__name__)

WARN_FRACTION = Decimal("0.8")
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_LOCK_NAMESPACE = 0x4A53  # "JS": spend-guard locks, distinct from audit locks
ACTOR = "system:spend_guard"

Notifier = Callable[[Session, uuid.UUID, push.Kind, datetime], None]
Clock = Callable[[], datetime]


def clean_request_id(value: str | None) -> str | None:
    """The provider's request id if it has the expected shape, else None."""
    if value is None or not _REQUEST_ID.fullmatch(value):
        return None
    return value


@dataclass(frozen=True)
class Limits:
    """Budget caps in USD."""

    daily_usd: Decimal
    monthly_usd: Decimal

    @classmethod
    def from_settings(cls, settings: Settings) -> Limits:
        """Read the caps from settings."""
        return cls(
            daily_usd=settings.llm_daily_budget_usd,
            monthly_usd=settings.llm_monthly_budget_usd,
        )


@dataclass(frozen=True)
class PeriodSpend:
    """Spend in one period."""

    period: str  # "day" | "month"
    start: date
    spent_usd: Decimal
    limit_usd: Decimal

    @property
    def remaining_usd(self) -> Decimal:
        """What's left, never negative."""
        return max(self.limit_usd - self.spent_usd, Decimal(0))


@dataclass(frozen=True)
class DbReservation:
    """A hold on budget: one ``reserved`` row in ``llm_usage``."""

    id: uuid.UUID
    owner_id: uuid.UUID
    amount_usd: Decimal


def period_starts(now: datetime, zone: tzinfo = UTC) -> tuple[datetime, datetime]:
    """Start of the current day and month in ``zone`` (the owner's time
    zone), as aware datetimes."""
    local = now.astimezone(zone)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    # Rebuild from the date so a DST change since the 1st gets its offset.
    month = datetime(day.year, day.month, 1, tzinfo=zone)
    return day, month


def _lock_owner(db: Session, owner_id: uuid.UUID) -> None:
    # A timeout raises, so the reservation fails closed (no model call).
    lock_owner(db, _LOCK_NAMESPACE, owner_id)


def _spent_since(db: Session, owner_id: uuid.UUID, since: datetime) -> Decimal:
    """Settled costs plus open holds created since ``since``."""
    amount = func.coalesce(
        func.sum(func.coalesce(LlmUsage.cost_usd, LlmUsage.reserved_usd)), 0
    )
    total = db.scalar(
        select(amount).where(
            LlmUsage.owner_id == owner_id,
            LlmUsage.status != "released",
            LlmUsage.created_at >= since,
        )
    )
    return Decimal(total or 0)


def current_spend(
    db: Session, owner_id: uuid.UUID, limits: Limits, now: datetime
) -> tuple[PeriodSpend, PeriodSpend]:
    """Today's and this month's spend for ``owner_id``, in the owner's
    time zone."""
    day_start, month_start = period_starts(now, owner_zone(db, owner_id))
    return (
        PeriodSpend(
            "day",
            day_start.date(),
            _spent_since(db, owner_id, day_start),
            limits.daily_usd,
        ),
        PeriodSpend(
            "month",
            month_start.date(),
            _spent_since(db, owner_id, month_start),
            limits.monthly_usd,
        ),
    )


def _first_alert(
    db: Session, owner_id: uuid.UUID, spend: PeriodSpend, level: str
) -> bool:
    """Record an alert for this period and level; True only the first time."""
    stmt = (
        insert(LlmBudgetAlert)
        .values(
            id=uuid.uuid4(),
            owner_id=owner_id,
            period=spend.period,
            period_start=spend.start,
            level=level,
        )
        .on_conflict_do_nothing(constraint="uq_llm_budget_alerts_once")
        .returning(LlmBudgetAlert.id)
    )
    return db.scalar(stmt) is not None


def push_notifier(settings: Settings) -> Notifier:
    """Send a fixed push when VAPID is configured; never raise."""

    def notify(
        db: Session, owner_id: uuid.UUID, kind: push.Kind, now: datetime
    ) -> None:
        try:
            push.send(db, settings, owner_id=owner_id, kind=kind, now=now)
        except push.PushNotConfiguredError:
            return
        except Exception:
            # A failed push must not change the budget decision.
            logger.warning("budget push failed", extra={"kind": kind.value})

    return notify


class DbSpendGuard:
    """Postgres-backed :class:`jarvis_agents.gateway.SpendGuard`."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        limits: Limits,
        notify: Notifier,
        clock: Clock | None = None,
    ) -> None:
        self._factory = session_factory
        self._limits = limits
        self._notify = notify
        self._clock = clock or (lambda: datetime.now(UTC))

    @property
    def limits(self) -> Limits:
        """The caps this guard enforces."""
        return self._limits

    # --- SpendGuard protocol (async; DB work runs in a worker thread) ---------

    async def reserve(
        self,
        owner_id: uuid.UUID,
        role: Role,
        model: str,
        amount_usd: Decimal,
        within: DbReservation | None = None,
    ) -> DbReservation:
        """Hold ``amount_usd`` or raise :class:`BudgetExceededError`;
        ``within`` is an envelope to draw from (see the protocol)."""
        return await anyio.to_thread.run_sync(
            self.reserve_sync, owner_id, role, model, amount_usd, within
        )

    async def settle(
        self,
        reservation: DbReservation,
        usage: Usage,
        cost_usd: Decimal,
        provider_request_id: str | None = None,
    ) -> None:
        """Record the actual cost."""
        await anyio.to_thread.run_sync(
            self.settle_sync, reservation, usage, cost_usd, provider_request_id
        )

    async def release(self, reservation: DbReservation) -> None:
        """Drop the hold."""
        await anyio.to_thread.run_sync(self.release_sync, reservation)

    # --- Synchronous implementation ---------------------------------------------

    def reserve_sync(
        self,
        owner_id: uuid.UUID,
        role: Role,
        model: str,
        amount_usd: Decimal,
        within: DbReservation | None = None,
    ) -> DbReservation:
        """See :meth:`reserve`."""
        if amount_usd < 0:
            msg = "reservation must not be negative"
            raise ValueError(msg)
        now = self._clock()
        with self._factory() as db, db.begin():
            _lock_owner(db, owner_id)
            periods = current_spend(db, owner_id, self._limits, now)
            # Drawn from an open envelope of this owner: that money is
            # already counted as spent, so only the rest is new (#141).
            envelope = (
                db.get(LlmUsage, within.id, with_for_update=True)
                if within is not None
                else None
            )
            draw = Decimal(0)
            if (
                envelope is not None
                and envelope.owner_id == owner_id
                and envelope.status == "reserved"
                and envelope.reserved_usd is not None
            ):
                draw = min(amount_usd, envelope.reserved_usd)
            # The envelope's money counts in the periods it was made in. A
            # draw after midnight (or the month's turn) is new money for the
            # new period, so it is not subtracted there (review of #198, #208).
            made = (
                envelope.created_at.astimezone(owner_zone(db, owner_id)).date()
                if envelope is not None and draw
                else None
            )
            over = [
                p
                for p in periods
                if p.spent_usd
                - (draw if made is not None and made >= p.start else 0)
                + amount_usd
                > p.limit_usd
            ]
            if over:
                self._on_stop(db, owner_id, over, now)
                refused = True
            else:
                if envelope is not None and draw:
                    envelope.reserved_usd -= draw
                row = LlmUsage(
                    id=uuid.uuid4(),
                    owner_id=owner_id,
                    role=role.value,
                    model=model,
                    status="reserved",
                    reserved_usd=amount_usd,
                )
                db.add(row)
                refused = False
        if refused:
            names = ", ".join(p.period for p in over)
            msg = f"model budget reached ({names})"
            raise BudgetExceededError(msg)
        return DbReservation(id=row.id, owner_id=owner_id, amount_usd=amount_usd)

    def settle_sync(
        self,
        reservation: DbReservation,
        usage: Usage,
        cost_usd: Decimal,
        provider_request_id: str | None = None,
    ) -> None:
        """See :meth:`settle`. The provider request id is kept only when it
        has the expected shape (``req_…``-style: letters, digits, ``_`` and
        ``-``, at most 128), so the column can't carry anything else."""
        now = self._clock()
        with self._factory() as db, db.begin():
            _lock_owner(db, reservation.owner_id)
            row = self._open_row(db, reservation)
            row.status = "settled"
            row.settled_at = now
            row.cost_usd = cost_usd
            row.input_tokens = usage.input_tokens
            row.cache_write_5m_tokens = usage.cache_write_5m_tokens
            row.cache_write_1h_tokens = usage.cache_write_1h_tokens
            row.cache_read_tokens = usage.cache_read_tokens
            row.output_tokens = usage.output_tokens
            row.provider_request_id = clean_request_id(provider_request_id)
            db.flush()
            for period in current_spend(db, reservation.owner_id, self._limits, now):
                if period.limit_usd > 0 and period.spent_usd >= (
                    period.limit_usd * WARN_FRACTION
                ):
                    self._on_warn(db, reservation.owner_id, period, now)

    def release_sync(self, reservation: DbReservation) -> None:
        """See :meth:`release`. Releasing a hold that is already closed (an
        orphan sweep charged it, or it was released) does nothing: a release
        runs in ``finally`` blocks and must never hide the real way out
        (review of #198, #208)."""
        now = self._clock()
        with self._factory() as db, db.begin():
            row = db.get(LlmUsage, reservation.id, with_for_update=True)
            if (
                row is None
                or row.owner_id != reservation.owner_id
                or row.status != "reserved"
            ):
                logger.warning("release of a closed model hold ignored")
                return
            row.status = "released"
            row.settled_at = now
            row.cost_usd = Decimal(0)

    def summary(self, owner_id: uuid.UUID) -> tuple[PeriodSpend, PeriodSpend]:
        """Today's and this month's spend (read-only)."""
        with self._factory() as db:
            return current_spend(db, owner_id, self._limits, self._clock())

    # --- helpers -----------------------------------------------------------------

    @staticmethod
    def _open_row(db: Session, reservation: DbReservation) -> LlmUsage:
        row = db.get(LlmUsage, reservation.id, with_for_update=True)
        if (
            row is None
            or row.owner_id != reservation.owner_id
            or row.status != "reserved"
        ):
            msg = "unknown or already closed reservation"
            raise RuntimeError(msg)
        return row

    def _on_stop(
        self,
        db: Session,
        owner_id: uuid.UUID,
        over: list[PeriodSpend],
        now: datetime,
    ) -> None:
        new = [p for p in over if _first_alert(db, owner_id, p, "stop")]
        for p in new:
            audit.append(
                db,
                owner_id=owner_id,
                actor=ACTOR,
                action="llm.budget_stop",
                target=p.period,
                details={
                    "period_start": p.start.isoformat(),
                    "spent_usd": str(p.spent_usd),
                    "limit_usd": str(p.limit_usd),
                },
                now=now,
            )
        if new:
            self._notify(db, owner_id, push.Kind.BUDGET_STOPPED, now)
        logger.warning(
            "model call refused: budget",
            extra={"periods": [p.period for p in over]},
        )

    def _on_warn(
        self, db: Session, owner_id: uuid.UUID, period: PeriodSpend, now: datetime
    ) -> None:
        if not _first_alert(db, owner_id, period, "warn"):
            return
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action="llm.budget_warning",
            target=period.period,
            details={
                "period_start": period.start.isoformat(),
                "spent_usd": str(period.spent_usd),
                "limit_usd": str(period.limit_usd),
            },
            now=now,
        )
        self._notify(db, owner_id, push.Kind.BUDGET_WARNING, now)


# A hold older than this belongs to a process that died. The longest live
# hold is the Board's envelope (#141): held for at most a run's 10-minute
# deadline plus one 5-minute call. Twice that leaves room for clock skew
# and a slow release (review of #198, #208).
ORPHAN_AFTER = timedelta(minutes=30)


def settle_orphaned_holds(factory: sessionmaker[Session]) -> int:
    """Charge holds left open by a killed process at their full amount and
    close them (#64 review). The call may have been billed, so the ledger
    counts the worst case (never low), and the hold stops blocking budget.
    Returns how many were closed."""
    with factory() as db, db.begin():
        closed = db.execute(
            update(LlmUsage)
            .where(
                LlmUsage.status == "reserved",
                LlmUsage.created_at < func.now() - ORPHAN_AFTER,
            )
            .values(
                status="settled",
                cost_usd=LlmUsage.reserved_usd,
                settled_at=func.now(),
            )
            .returning(LlmUsage.id)
        ).all()
    if closed:
        logger.warning("orphaned model holds charged", extra={"count": len(closed)})
    return len(closed)


def build_gateway(
    settings: Settings, session_factory: sessionmaker[Session] | None
) -> Gateway[DbReservation] | None:
    """The app's gateway, or None when no model key or database is configured.

    Raises when the redactor is required (the laptop) but not configured:
    every entry point gets the same check, not only the app's startup."""
    if settings.require_redactor and (
        settings.redactor_url is None or settings.redactor_token is None
    ):
        msg = "JARVIS_REQUIRE_REDACTOR is set but the redactor is not configured"
        raise RuntimeError(msg)
    if settings.anthropic_api_key is None or session_factory is None:
        return None
    from jarvis_agents.anthropic_provider import AnthropicProvider

    second_layer = None
    if settings.redactor_url is not None and settings.redactor_token is not None:
        # The local redaction model (#155, ADR 0033); failures refuse the call.
        from jarvis_core.llm.redactor_client import RedactorClient

        second_layer = RedactorClient(
            settings.redactor_url, settings.redactor_token.get_secret_value()
        )
    return Gateway(
        settings.role_models(),
        AnthropicProvider(settings.anthropic_api_key.get_secret_value()),
        make_spend_guard(session_factory, settings),
        second_layer=second_layer,
    )


def make_spend_guard(
    session_factory: sessionmaker[Session], settings: Settings
) -> DbSpendGuard:
    """The production guard: caps from settings, alerts by push."""
    return DbSpendGuard(
        session_factory, Limits.from_settings(settings), push_notifier(settings)
    )
