"""Counts for the app's tab badges (#390).

Read-only: unlike ``GET /approvals``, which marks the pending approvals it
lists as seen (and so stops their push reminders, #32), counting here
changes nothing. Owner-scoped like every route.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, or_, select

from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.db.models import Approval

router = APIRouter(tags=["badges"], dependencies=[Depends(require_principal)])


class BadgesOut(BaseModel):
    """What waits for the owner."""

    approvals_waiting: int


@router.get("/badges")
def badges(principal: CurrentPrincipal, db: DbSession) -> BadgesOut:
    """Pending approvals that haven't expired, for the Approvals tab badge."""
    waiting = db.scalar(
        select(func.count())
        .select_from(Approval)
        .where(
            Approval.owner_id == principal.user_id,
            Approval.status == "pending",
            or_(Approval.expires_at.is_(None), Approval.expires_at > func.now()),
        )
    )
    return BadgesOut(approvals_waiting=int(waiting or 0))
