"""Drafts API (#138): the owner's Marketing & Content drafts.

List, read, edit and discard. **There is no route that posts, sends,
publishes or schedules a draft**, and none may be added without an owner
decision: drafts stay in the app and the owner copies them out (owner
decision 2026-12-05; the route-walk eval checks this module's routes).

Every route needs a session and sees only the caller's rows; another
owner's draft is a 404. Edits and discards are audited by code with field
names only; draft text is the owner's data and stays out of the log. An
edited draft is marked ``edited``: its facts were verified before the edit,
not after.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator
from sqlalchemy import select

from jarvis_core import audit
from jarvis_core.api.common import Cursor, Limit, Page, keyset_desc, not_found, page_of
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.auth.service import Principal
from jarvis_core.db.models import ContentDraft
from jarvis_guardian.dlp import Ref

router = APIRouter(
    prefix="/drafts",
    tags=["drafts"],
    dependencies=[Depends(require_principal)],
)

Kind = Literal["post", "email", "article", "page_copy", "outline"]
Status = Literal["draft", "discarded"]
DraftTitle = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
Body = Annotated[str, StringConstraints(min_length=1, max_length=8000, pattern=r"\S")]


class DraftOut(BaseModel):
    """A draft as the app sees it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    task_id: uuid.UUID | None
    message_id: uuid.UUID | None
    kind: Kind
    title: str
    audience: str
    channel: str
    body: str
    status: Status
    edited: bool
    created_at: datetime
    updated_at: datetime


class DraftPatch(BaseModel):
    """Edit a draft's title or body. Send only the fields to change."""

    model_config = ConfigDict(extra="forbid")

    title: DraftTitle | None = None
    body: Body | None = None

    @model_validator(mode="after")
    def _something(self) -> DraftPatch:
        if not self.model_fields_set:
            msg = "nothing to change"
            raise ValueError(msg)
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                msg = f"{name} can't be empty"
                raise ValueError(msg)
        return self


def _owned(
    db: DbSession, principal: Principal, draft_id: uuid.UUID, *, lock: bool = True
) -> ContentDraft:
    stmt = select(ContentDraft).where(
        ContentDraft.id == draft_id, ContentDraft.owner_id == principal.user_id
    )
    row = db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise not_found()
    return row


def _record(
    db: DbSession,
    principal: Principal,
    row: ContentDraft,
    action: str,
    fields: list[str],
) -> DraftOut:
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action=f"draft.{action}",
        target=Ref.of("draft", row.id),
        details={"fields": fields} if fields else {},
    )
    db.refresh(row)
    return DraftOut.model_validate(row)


@router.get("")
def list_drafts(
    principal: CurrentPrincipal,
    db: DbSession,
    status_filter: Annotated[Status, Query(alias="status")] = "draft",
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[DraftOut]:
    """The caller's drafts, newest first (live ones unless asked)."""
    stmt = select(ContentDraft).where(
        ContentDraft.owner_id == principal.user_id, ContentDraft.status == status_filter
    )
    rows = list(
        db.scalars(
            keyset_desc(stmt, ContentDraft.created_at, ContentDraft.id, cursor, limit)
        )
    )
    return Page[DraftOut].model_validate(page_of(rows, limit, DraftOut))


@router.get("/{draft_id}")
def get_draft(
    draft_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> DraftOut:
    """One draft."""
    return DraftOut.model_validate(_owned(db, principal, draft_id, lock=False))


@router.patch("/{draft_id}")
def edit_draft(
    draft_id: uuid.UUID, body: DraftPatch, principal: CurrentPrincipal, db: DbSession
) -> DraftOut:
    """Edit the title or body of a live draft. Marks it edited."""
    row = _owned(db, principal, draft_id)
    if row.status != "draft":
        raise HTTPException(status.HTTP_409_CONFLICT, f"not_allowed_when_{row.status}")
    changed = sorted(
        n for n in body.model_fields_set if getattr(row, n) != getattr(body, n)
    )
    for name in changed:
        setattr(row, name, getattr(body, name))
    if changed:
        row.edited = True
    return _record(db, principal, row, "edited", changed)


@router.post("/{draft_id}/discard")
def discard_draft(
    draft_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> DraftOut:
    """Discard a draft. It stays listed under ``status=discarded``."""
    row = _owned(db, principal, draft_id)
    if row.status != "draft":
        raise HTTPException(status.HTTP_409_CONFLICT, f"not_allowed_when_{row.status}")
    row.status = "discarded"
    return _record(db, principal, row, "discarded", [])
