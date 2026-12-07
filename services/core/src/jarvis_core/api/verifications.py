"""Verification desk stats (#56) and the verifier eval (#62).

Owner-scoped and session-protected like every route. Counts only: no
text, no item content. Starting the eval needs a passkey step-up and is
refused outside staging (:mod:`jarvis_core.verifier_eval`).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, field_serializer
from sqlalchemy import select

from jarvis_agents.gateway import Gateway
from jarvis_core import verification, verifier_eval
from jarvis_core.api.chat import get_gateway
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.auth.service import require_recent_auth
from jarvis_core.db.models import VerifierEvalRun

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


class EvalRunOut(BaseModel):
    """A verifier eval run and, once done, its report (counts, rates with
    Wilson 95% intervals, costs; amounts are decimal strings in USD)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    fixtures_version: int
    estimate_usd: Decimal
    cost_usd: Decimal | None
    failure: str | None
    report: dict[str, Any] | None

    @field_serializer("estimate_usd", "cost_usd")
    def _usd(self, value: Decimal | None) -> str | None:
        return None if value is None else str(value)


_REFUSAL = {
    "staging_only": status.HTTP_403_FORBIDDEN,
    "developer_only": status.HTTP_403_FORBIDDEN,
    "no_model": status.HTTP_503_SERVICE_UNAVAILABLE,
    "already_running": status.HTTP_409_CONFLICT,
    "over_budget": status.HTTP_409_CONFLICT,
}


@router.post("/eval", status_code=status.HTTP_202_ACCEPTED)
def start_eval(
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
    gateway: Annotated[Gateway[Any] | None, Depends(get_gateway)],
) -> EvalRunOut:
    """Queue the verifier eval (#62): staging only, passkey step-up, and the
    worst case must fit in today's and this month's remaining budget."""
    require_recent_auth(settings, principal)
    try:
        run = verifier_eval.start(
            db, settings, gateway, principal.user_id, principal.actor
        )
    except verifier_eval.EvalRefusedError as exc:
        raise HTTPException(_REFUSAL[exc.code], exc.code) from None
    db.commit()
    db.refresh(run)
    return EvalRunOut.model_validate(run)


class EvalAvailableOut(BaseModel):
    """Whether the app shows the verifier eval at all (#378)."""

    available: bool


@router.get("/eval/available")
def eval_available(settings: SettingsDep) -> EvalAvailableOut:
    """True only on staging with developer tools on; owners never see it."""
    return EvalAvailableOut(available=verifier_eval.available(settings))


@router.get("/eval/latest")
def latest_eval(principal: CurrentPrincipal, db: DbSession) -> EvalRunOut | None:
    """The caller's most recent verifier eval run, or null."""
    run = db.scalars(
        select(VerifierEvalRun)
        .where(VerifierEvalRun.owner_id == principal.user_id)
        .order_by(VerifierEvalRun.created_at.desc())
        .limit(1)
    ).first()
    return None if run is None else EvalRunOut.model_validate(run)
