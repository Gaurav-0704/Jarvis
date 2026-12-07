"""Go ahead with a paused turn (ADR 0043 D4, #419).

A turn whose model-budget estimate is above the owner's ask-first amount
stops before its department runs (:mod:`jarvis_core.plan_cost`). The app
shows the pending pause (``GET /tasks/{id}/confirmation``) with "Go ahead
(up to $X)", which posts that pause's id.

The id is single use and bound to one owner, task and turn. The post is
refused, and nothing runs, when the id is:

* another owner's, or for another task: 404;
* already used: 409 ``used``;
* replaced by a newer turn on the task, or followed by a newer owner
  message: 409 ``other_turn``;
* past its expiry: 409 ``stale``.

Confirming marks the row used in the same locked transaction that queues
the run, so a replayed request does nothing. The run then holds exactly the
confirmed amount as a hard cap. Audited with ids and codes only.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select

from jarvis_agents.gateway import Gateway
from jarvis_core import audit, plan_cost
from jarvis_core.api.chat import Factory, get_gateway, queue_ceo_run
from jarvis_core.api.tasks import owned_task
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.db.models import Message, PlanConfirmation
from jarvis_guardian.dlp import Ref

router = APIRouter(
    prefix="/tasks", tags=["tasks"], dependencies=[Depends(require_principal)]
)


class PendingOut(BaseModel):
    """A paused turn waiting for the owner. Amounts are USD, to the cent."""

    id: uuid.UUID
    estimate_usd: str
    limit_usd: str
    expires_at: datetime


class ConfirmedOut(BaseModel):
    """The pause was confirmed and the turn is queued."""

    status: str


def _newer_owner_message(db: DbSession, row: PlanConfirmation) -> bool:
    found = db.scalar(
        select(Message.id)
        .where(
            Message.owner_id == row.owner_id,
            Message.task_id == row.task_id,
            Message.role == "user",
            Message.created_at > row.created_at,
        )
        .limit(1)
    )
    return found is not None


@router.get("/{task_id}/confirmation")
def get_pending(
    task_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> PendingOut | None:
    """The pause waiting on this task, if any (and not expired)."""
    owned_task(db, principal, task_id)
    row = db.scalar(
        select(PlanConfirmation).where(
            PlanConfirmation.owner_id == principal.user_id,
            PlanConfirmation.task_id == task_id,
            PlanConfirmation.status == "pending",
        )
    )
    if row is None or row.expires_at <= datetime.now(UTC):
        return None
    if _newer_owner_message(db, row):
        return None
    return PendingOut(
        id=row.id,
        estimate_usd=plan_cost.dollars(row.estimate_usd),
        limit_usd=plan_cost.dollars(plan_cost.threshold_usd(db, principal.user_id)),
        expires_at=row.expires_at,
    )


@router.post(
    "/{task_id}/confirm/{confirmation_id}", status_code=status.HTTP_202_ACCEPTED
)
def confirm(
    task_id: uuid.UUID,
    confirmation_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    gateway: Annotated[Gateway[Any] | None, Depends(get_gateway)],
    background: BackgroundTasks,
    factory: Factory,
) -> ConfirmedOut:
    """Go ahead with exactly this paused turn, within its estimate."""
    owned_task(db, principal, task_id)
    row = db.scalar(
        select(PlanConfirmation)
        .where(
            PlanConfirmation.id == confirmation_id,
            PlanConfirmation.owner_id == principal.user_id,
            PlanConfirmation.task_id == task_id,
        )
        .with_for_update()
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    now = datetime.now(UTC)
    reason = None
    if row.status in ("confirmed", "consumed"):
        reason = "used"
    elif row.status == "superseded" or _newer_owner_message(db, row):
        reason = "other_turn"
    elif row.expires_at <= now:
        reason = "stale"
    target = Ref.of("plan_confirmation", row.id)
    if reason is not None:
        db.rollback()  # drop the lock; the refusal is recorded on its own
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="plan.confirm_refused",
            target=target,
            details={"reason": reason, "task": Ref.of("task", task_id)},
        )
        db.commit()
        raise HTTPException(status.HTTP_409_CONFLICT, reason)
    row.status = "confirmed"
    row.decided_at = now
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="plan.confirmed",
        target=target,
        details={
            "task": Ref.of("task", task_id),
            "estimate_usd": plan_cost.dollars(row.estimate_usd),
        },
    )
    # Commits this transaction (the row is used before the run can start).
    queue_ceo_run(db, background, factory, gateway, principal.user_id, task_id)
    db.commit()
    return ConfirmedOut(status="confirmed")
