"""Model spend for the signed-in owner: the summary (#49) and the daily
export used to reconcile the ledger with Anthropic's usage (#63).

Both are owner-scoped and hold counts and costs only, never prompt text.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, select

from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.db.models import LlmUsage
from jarvis_core.llm.spend import Limits, PeriodSpend, current_spend

router = APIRouter(dependencies=[Depends(require_principal)])


class PeriodOut(BaseModel):
    """Spend in one period. Amounts are decimal strings in USD."""

    start: date
    spent_usd: str
    limit_usd: str
    remaining_usd: str


class SpendOut(BaseModel):
    """Today's and this month's model spend (periods in the owner's time
    zone)."""

    day: PeriodOut
    month: PeriodOut


def _out(p: PeriodSpend) -> PeriodOut:
    return PeriodOut(
        start=p.start,
        spent_usd=str(p.spent_usd),
        limit_usd=str(p.limit_usd),
        remaining_usd=str(p.remaining_usd),
    )


@router.get("/llm/spend")
def get_spend(
    principal: CurrentPrincipal, db: DbSession, settings: SettingsDep
) -> SpendOut:
    """Model spend for the signed-in owner only."""
    day, month = current_spend(
        db, principal.user_id, Limits.from_settings(settings), datetime.now(UTC)
    )
    return SpendOut(day=_out(day), month=_out(month))


MAX_EXPORT_DAYS = 92


class UsageDayOut(BaseModel):
    """One UTC day and model: settled calls, tokens by type and cost.

    ``charged_at_hold`` counts calls that failed after they may have been
    billed (timeouts, dropped connections), charged at their worst case with
    no token counts; they are why the ledger can read higher than the
    Console.
    """

    day: date
    model: str
    calls: int
    charged_at_hold: int
    input_tokens: int
    cache_write_5m_tokens: int
    cache_write_1h_tokens: int
    cache_read_tokens: int
    output_tokens: int
    cost_usd: str


class UsageExportOut(BaseModel):
    """Per-day, per-model totals for ``from``..``to`` (UTC days, as the
    Console reports them)."""

    zone: str
    days: list[UsageDayOut]


@router.get("/llm/usage/daily")
def usage_daily(
    principal: CurrentPrincipal,
    db: DbSession,
    start: Annotated[date, Query(alias="from")],
    end: Annotated[date, Query(alias="to")],
) -> UsageExportOut:
    """The owner's settled model calls per UTC day and model, for comparing
    with Console usage (#63). At most 92 days."""
    if end < start or (end - start).days + 1 > MAX_EXPORT_DAYS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "bad_range")
    lo = datetime.combine(start, time.min, UTC)
    hi = datetime.combine(end + timedelta(days=1), time.min, UTC)
    day = func.date(func.timezone("UTC", LlmUsage.created_at)).label("day")
    no_usage = (
        LlmUsage.input_tokens
        + LlmUsage.output_tokens
        + LlmUsage.cache_read_tokens
        + LlmUsage.cache_write_5m_tokens
        + LlmUsage.cache_write_1h_tokens
    ) == 0
    rows = db.execute(
        select(
            day,
            LlmUsage.model,
            func.count(),
            func.count().filter(no_usage),
            func.sum(LlmUsage.input_tokens),
            func.sum(LlmUsage.cache_write_5m_tokens),
            func.sum(LlmUsage.cache_write_1h_tokens),
            func.sum(LlmUsage.cache_read_tokens),
            func.sum(LlmUsage.output_tokens),
            func.sum(LlmUsage.cost_usd),
        )
        .where(
            LlmUsage.owner_id == principal.user_id,
            LlmUsage.status == "settled",
            LlmUsage.created_at >= lo,
            LlmUsage.created_at < hi,
        )
        .group_by(day, LlmUsage.model)
        .order_by(day, LlmUsage.model)
    ).all()
    return UsageExportOut(
        zone="UTC",
        days=[
            UsageDayOut(
                day=r[0],
                model=r[1],
                calls=r[2],
                charged_at_hold=r[3],
                input_tokens=r[4],
                cache_write_5m_tokens=r[5],
                cache_write_1h_tokens=r[6],
                cache_read_tokens=r[7],
                output_tokens=r[8],
                cost_usd=str(r[9] or Decimal(0)),
            )
            for r in rows
        ],
    )
