"""Engineering items API (Phase 7, #212): list, read, discard.

An item is a GitHub issue draft and, unless it is owner-only, a
ready-to-run Claude Code prompt the owner copies. **No route files,
sends or runs anything**: filing an issue is Phase 7 slice 2, through a
signed approval and the executor. An owner-only item never has a prompt
(protected paths, CLAUDE.md rule 11; enforced by a database constraint).

Every route needs a session and sees only the caller's rows; another
owner's item is a 404. Discards are audited by code with ids only.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from jarvis_core import audit
from jarvis_core.api.common import Cursor, Limit, Page, keyset_desc, not_found, page_of
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.auth.service import Principal
from jarvis_core.db.models import EngineeringItem
from jarvis_guardian.dlp import Ref

router = APIRouter(
    prefix="/engineering",
    tags=["engineering"],
    dependencies=[Depends(require_principal)],
)

Status = Literal["draft", "filed", "discarded"]


class EngineeringItemOut(BaseModel):
    """An engineering item as the app sees it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    task_id: uuid.UUID | None
    message_id: uuid.UUID | None
    kind: Literal["fix", "feature"]
    title: str
    issue_body: str
    prompt: str | None
    owner_only: bool
    labels: list[str]
    status: Status
    created_at: datetime
    updated_at: datetime


def _owned(
    db: DbSession, principal: Principal, item_id: uuid.UUID, *, lock: bool = False
) -> EngineeringItem:
    stmt = select(EngineeringItem).where(
        EngineeringItem.id == item_id, EngineeringItem.owner_id == principal.user_id
    )
    row = db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise not_found()
    return row


@router.get("")
def list_items(
    principal: CurrentPrincipal,
    db: DbSession,
    status_filter: Annotated[Status, Query(alias="status")] = "draft",
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[EngineeringItemOut]:
    """The caller's items, newest first (drafts unless asked)."""
    stmt = select(EngineeringItem).where(
        EngineeringItem.owner_id == principal.user_id,
        EngineeringItem.status == status_filter,
    )
    rows = list(
        db.scalars(
            keyset_desc(
                stmt, EngineeringItem.created_at, EngineeringItem.id, cursor, limit
            )
        )
    )
    return Page[EngineeringItemOut].model_validate(
        page_of(rows, limit, EngineeringItemOut)
    )


@router.get("/{item_id}")
def get_item(
    item_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> EngineeringItemOut:
    """One item."""
    return EngineeringItemOut.model_validate(_owned(db, principal, item_id))


@router.post("/{item_id}/discard")
def discard_item(
    item_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> EngineeringItemOut:
    """Discard a draft item."""
    row = _owned(db, principal, item_id, lock=True)
    if row.status != "draft":
        raise HTTPException(status.HTTP_409_CONFLICT, f"not_allowed_when_{row.status}")
    row.status = "discarded"
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="engineering.item_discarded",
        target=Ref.of("engineering_item", row.id),
        details={},
    )
    db.refresh(row)
    return EngineeringItemOut.model_validate(row)
