"""Model spend summary for the signed-in owner (#49)."""

from __future__ import annotations

from datetime import UTC, date, datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.llm.spend import Limits, PeriodSpend, current_spend

router = APIRouter(dependencies=[Depends(require_principal)])


class PeriodOut(BaseModel):
    """Spend in one period. Amounts are decimal strings in USD."""

    start: date
    spent_usd: str
    limit_usd: str
    remaining_usd: str


class SpendOut(BaseModel):
    """Today's and this month's model spend (UTC periods)."""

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
