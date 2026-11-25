"""Held-back scope items (#58 follow-up): the owner reviews what the
scope guard held back in a task, and releases or dismisses each item.

Only these owner actions change a held item; nothing is released
automatically. Every route needs a session and sees only the caller's
items (another owner's is a 404). Releases and dismissals are audited
with ids, kind and reason only.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select

from jarvis_core import scope_guard
from jarvis_core.api.sources import SourceOut, links
from jarvis_core.api.tasks import owned_task
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.db.models import HeldItem

router = APIRouter(tags=["held"], dependencies=[Depends(require_principal)])


class HeldItemOut(BaseModel):
    """An item the scope guard held back, and why."""

    id: uuid.UUID
    task_id: uuid.UUID
    round: int
    kind: str
    reason: Literal["kind_not_in_scope", "person_not_in_scope"]
    status: Literal["held", "released", "dismissed"]
    text: str
    who: str
    due: str
    sources: list[SourceOut]
    created_at: datetime
    decided_at: datetime | None


class ReleasedOut(BaseModel):
    """The released item, and the record it became (if any)."""

    item: HeldItemOut
    record: str | None


def _out(db: DbSession, row: HeldItem) -> HeldItemOut:
    item = scope_guard.item_from_json(row.item)
    found = links(db, row.owner_id, item.sources)
    return HeldItemOut(
        id=row.id,
        task_id=row.task_id,
        round=row.round,
        kind=row.kind,
        reason=row.reason,  # type: ignore[arg-type]
        status=row.status,  # type: ignore[arg-type]
        text=item.text,
        who=item.who,
        due=item.due_text,
        sources=[found[s] for s in item.sources],
        created_at=row.created_at,
        decided_at=row.decided_at,
    )


def _owned(db: DbSession, principal: CurrentPrincipal, held_id: uuid.UUID) -> HeldItem:
    row = db.scalar(
        select(HeldItem)
        .where(HeldItem.id == held_id, HeldItem.owner_id == principal.user_id)
        .with_for_update()
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    return row


@router.get("/tasks/{task_id}/held")
def list_held(
    task_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> list[HeldItemOut]:
    """Everything the scope guard held back in this task, oldest first."""
    owned_task(db, principal, task_id)
    rows = db.scalars(
        select(HeldItem)
        .where(HeldItem.owner_id == principal.user_id, HeldItem.task_id == task_id)
        .order_by(HeldItem.created_at, HeldItem.round)
    )
    return [_out(db, r) for r in rows]


@router.post("/held/{held_id}/release")
def release_held(
    held_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> ReleasedOut:
    """Release a held item at the owner's request (409 if already decided)."""
    row = _owned(db, principal, held_id)
    try:
        record = scope_guard.release(
            db, row, actor=principal.actor, now=datetime.now(UTC)
        )
    except scope_guard.HeldItemError:
        raise HTTPException(status.HTTP_409_CONFLICT, f"already_{row.status}") from None
    return ReleasedOut(item=_out(db, row), record=str(record) if record else None)


@router.post("/held/{held_id}/dismiss")
def dismiss_held(
    held_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> HeldItemOut:
    """Dismiss a held item (409 if already decided)."""
    row = _owned(db, principal, held_id)
    try:
        scope_guard.dismiss(db, row, actor=principal.actor, now=datetime.now(UTC))
    except scope_guard.HeldItemError:
        raise HTTPException(status.HTTP_409_CONFLICT, f"already_{row.status}") from None
    return _out(db, row)
