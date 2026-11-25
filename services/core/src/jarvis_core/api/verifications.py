"""Verification desk stats (#56): how often L1 rejects or flags, by reason.

Owner-scoped and session-protected like every route. Counts only: no
text, no item content.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from jarvis_core import verification
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal

router = APIRouter(
    prefix="/verifications",
    tags=["verifications"],
    dependencies=[Depends(require_principal)],
)


class Rate(BaseModel):
    """How many desk runs had this reason, and the share of all runs."""

    count: int
    rate: float


class L1Stats(BaseModel):
    """L1 outcomes over desk runs where L1 ran."""

    runs: int
    rejects: dict[str, Rate]
    flags: dict[str, Rate]


@router.get("/l1")
def l1_stats(
    principal: CurrentPrincipal,
    db: DbSession,
    since: Annotated[datetime | None, Query()] = None,
    subject: Annotated[str | None, Query(max_length=32)] = None,
) -> L1Stats:
    """L1 reject and flag rates by reason for the caller's desk runs."""
    rates = verification.l1_reject_rates(
        db, principal.user_id, since=since, subject=subject
    )

    def table(counts: dict[str, int]) -> dict[str, Rate]:
        shares = rates.rate(counts)
        return {k: Rate(count=v, rate=shares[k]) for k, v in sorted(counts.items())}

    return L1Stats(
        runs=rates.runs, rejects=table(rates.rejects), flags=table(rates.flags)
    )
