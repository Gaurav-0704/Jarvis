"""Approvals: read-only in Phase 1 (issue #28). Protected path (rule 11).

There is deliberately **no** approve, reject or execute endpoint here. The
executor (Phase 3) is the only component that runs approved actions, and
it verifies a signed approval first (rule 1). Until then approvals are
records the owner can read.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from jarvis_core.api.common import Cursor, Limit, Page, keyset_desc, not_found, page_of
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.db.models import Approval

router = APIRouter(
    prefix="/approvals", tags=["approvals"], dependencies=[Depends(require_principal)]
)

ApprovalStatus = Literal["pending", "approved", "rejected", "expired"]


class ApprovalOut(BaseModel):
    """What would happen, to what, and how risky it is."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    task_id: uuid.UUID | None
    action: str
    target: str
    summary: str
    risk: Literal["low", "medium", "high"]
    status: ApprovalStatus
    created_at: datetime
    expires_at: datetime | None
    decided_at: datetime | None


@router.get("")
def list_approvals(
    principal: CurrentPrincipal,
    db: DbSession,
    status_filter: Annotated[ApprovalStatus | None, Query(alias="status")] = None,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[ApprovalOut]:
    """The caller's approvals, newest first. Pending approvals shown here
    count as opened: they're marked seen, which stops push reminders (#32)."""
    stmt = select(Approval).where(Approval.owner_id == principal.user_id)
    if status_filter:
        stmt = stmt.where(Approval.status == status_filter)
    rows = list(
        db.scalars(keyset_desc(stmt, Approval.created_at, Approval.id, cursor, limit))
    )
    shown = rows[:limit]
    now = datetime.now(UTC)
    for row in shown:
        if row.status == "pending" and row.seen_at is None:
            row.seen_at = now
    db.flush()
    return Page[ApprovalOut].model_validate(page_of(rows, limit, ApprovalOut))


@router.get("/{approval_id}")
def get_approval(
    approval_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> ApprovalOut:
    """One approval. Opening it marks it seen, which stops push reminders
    (#32); that is the only thing a read changes."""
    row = db.scalar(
        select(Approval).where(
            Approval.id == approval_id, Approval.owner_id == principal.user_id
        )
    )
    if row is None:
        raise not_found()
    if row.seen_at is None:
        row.seen_at = datetime.now(UTC)
        db.flush()
    return ApprovalOut.model_validate(row)
