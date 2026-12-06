"""Engineering items API (Phase 7, #212, #214): list, read, discard, and
propose filing.

An item is a GitHub issue draft and, unless it is owner-only, a
ready-to-run Claude Code prompt the owner copies. **No route files, sends
or runs anything**: ``POST /engineering/{id}/file`` only makes a
``github.issue.create`` approval (instance operator only, owner decision
D1); the owner signs it with a passkey and the executor files it (ADR
0040). An owner-only item never has a prompt (protected paths, CLAUDE.md
rule 11; enforced by a database constraint), and the prompt is never filed.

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

from jarvis_core import audit, engineering_filing
from jarvis_core.api.common import Cursor, Limit, Page, keyset_desc, not_found, page_of
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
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
    # The filed issue, once its approval ran (ADR 0040).
    issue_number: int | None = None
    issue_url: str | None = None


def _out(db: DbSession, row: EngineeringItem) -> EngineeringItemOut:
    out = EngineeringItemOut.model_validate(row)
    issue = engineering_filing.issue_of(db, row.owner_id, row.id)
    if issue is None:
        return out
    return out.model_copy(update={"issue_number": issue[0], "issue_url": issue[1]})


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
    page = Page[EngineeringItemOut].model_validate(
        page_of(rows, limit, EngineeringItemOut)
    )
    return page.model_copy(
        update={"items": [_out(db, r) for r in rows[: len(page.items)]]}
    )


@router.get("/{item_id}")
def get_item(
    item_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> EngineeringItemOut:
    """One item."""
    return _out(db, _owned(db, principal, item_id))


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
    return _out(db, row)


class GitHubStatus(BaseModel):
    """What Settings shows: never the token."""

    configured: bool
    repo: str | None
    can_file: bool


@router.get("/github/status")
def github_status(principal: CurrentPrincipal, settings: SettingsDep) -> GitHubStatus:
    """Whether filing is set up, the repository, and whether the caller is
    the instance operator who may file."""
    return GitHubStatus(
        configured=settings.github_configured(),
        repo=settings.engineering_repo,
        can_file=engineering_filing.can_file(settings, principal.user_id),
    )


class FileOut(BaseModel):
    """The pending approval the owner now signs or rejects."""

    approval_id: uuid.UUID


_FILE_STATUS = {
    "not_found": status.HTTP_404_NOT_FOUND,
    "not_operator": status.HTTP_403_FORBIDDEN,
    "github_not_configured": status.HTTP_409_CONFLICT,
    "already_proposed": status.HTTP_409_CONFLICT,
    "filed_without_label": status.HTTP_409_CONFLICT,
}


@router.post("/{item_id}/file")
def propose_filing(
    item_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> FileOut:
    """Propose filing this draft as a GitHub issue. Nothing is filed until
    the owner approves the card with a passkey."""
    try:
        card = engineering_filing.propose(
            db,
            settings,
            owner_id=principal.user_id,
            actor=principal.actor,
            item_id=item_id,
        )
    except engineering_filing.FilingError as exc:
        code = _FILE_STATUS.get(exc.code)
        if code is None:
            code = (
                status.HTTP_409_CONFLICT
                if exc.code.startswith("not_allowed_when_")
                else status.HTTP_400_BAD_REQUEST
            )
        raise HTTPException(code, exc.code) from None
    return FileOut(approval_id=card.id)
