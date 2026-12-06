"""Web research pages (Phase 5 slice 3, ADR 0028).

* ``POST /web/fetch`` proposes fetching up to five pages the owner named:
  a ``web.fetch`` approval, nothing more. Nothing is fetched until the owner
  signs the card with a passkey; then only the executor fetches, through the
  ``web_fetch`` egress purpose, and only the hosts in that signed card.
* ``POST /web/pages/purge`` deletes the text of one card's or one task's
  pages (#269); the scheduler does the same after the retention period.
* ``GET /web/pages`` lists what was fetched for one approval: URL, status,
  size and flags. **Never the page text**: it is untrusted, and only the
  quarantined web reader reads it (ADR 0014).

There is no route that fetches anything. Every route needs a session and
sees only the caller's rows; another owner's task or approval is a 404.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select

from jarvis_core import approvals, audit, web_research
from jarvis_core.actions import MAX_WEB_PAGES, WebFetch
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.db.models import Approval, Task, WebPage
from jarvis_guardian.dlp import Ref

router = APIRouter(
    prefix="/web",
    tags=["web"],
    dependencies=[Depends(require_principal)],
)

Url = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
]


class FetchIn(BaseModel):
    """Pages the owner wants read for a task (one card, one passkey)."""

    urls: list[Url] = Field(min_length=1, max_length=MAX_WEB_PAGES)
    task_id: uuid.UUID | None = None


class FetchOut(BaseModel):
    """The pending approval the owner now signs or rejects."""

    approval_id: uuid.UUID
    urls: list[str]


@router.post("/fetch")
def propose_fetch(
    body: FetchIn, principal: CurrentPrincipal, db: DbSession
) -> FetchOut:
    """Propose fetching these pages. Each URL is checked (https, no query
    string, no credentials, no reserved host, nothing the DLP filter flags)
    and shown to the owner in its canonical form."""
    if body.task_id is not None:
        task = db.get(Task, body.task_id)
        if task is None or task.owner_id != principal.user_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    try:
        typed = WebFetch(urls=tuple(body.urls))
    except ValueError as exc:
        code = "url_refused"
        for line in str(exc).splitlines():
            if "url refused: " in line:
                code = "url_" + line.split("url refused: ", 1)[1].split()[0]
                break
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, code) from None
    hosts = typed.hosts()
    count = len(typed.urls)
    try:
        proposal = approvals.propose(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="web.fetch",
            payload=typed.model_dump(mode="json"),
            summary=f"Read {count} web page{'s' if count > 1 else ''} for research",
            target=", ".join(hosts)[:500],
            source_ref=f"task:{body.task_id}" if body.task_id else None,
            task_id=body.task_id,
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.code) from None
    return FetchOut(approval_id=proposal.id, urls=list(typed.urls))


class PageOut(BaseModel):
    """A fetched page's metadata. Never its text."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    position: int
    url: str
    status: str
    error: str | None
    content_type: str | None
    chars: int
    flags: list[str]
    fetched_at: datetime


class PagesOut(BaseModel):
    """The pages of one approval, in card order, and how long page text is
    kept (the instance's setting, #269)."""

    items: list[PageOut]
    retention_days: int


@router.get("/pages")
def list_pages(
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
    approval_id: Annotated[uuid.UUID | None, Query()] = None,
    task_id: Annotated[uuid.UUID | None, Query()] = None,
) -> PagesOut:
    """What the executor fetched for one of the caller's approvals, or for
    one of the caller's tasks (exactly one of the two)."""
    if (approval_id is None) == (task_id is None):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "one_filter")
    stmt = select(WebPage).where(WebPage.owner_id == principal.user_id)
    if approval_id is not None:
        approval = db.get(Approval, approval_id)
        if approval is None or approval.owner_id != principal.user_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
        stmt = stmt.where(WebPage.approval_id == approval_id).order_by(WebPage.position)
    else:
        task = db.get(Task, task_id)
        if task is None or task.owner_id != principal.user_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
        # Grouped by card, each card's pages in card order.
        stmt = stmt.where(WebPage.task_id == task_id).order_by(
            WebPage.approval_id, WebPage.position
        )
    rows = db.scalars(stmt.limit(50)).all()
    return PagesOut(
        items=[PageOut.model_validate(r) for r in rows],
        retention_days=settings.web_page_retention_days,
    )


class PurgeIn(BaseModel):
    """Which pages to delete: one card's, or one task's (exactly one)."""

    approval_id: uuid.UUID | None = None
    task_id: uuid.UUID | None = None


class PurgeOut(BaseModel):
    """How many pages' text was deleted."""

    purged: int


@router.post("/pages/purge")
def purge_pages(body: PurgeIn, principal: CurrentPrincipal, db: DbSession) -> PurgeOut:
    """Delete the text and reading of the caller's fetched pages for one card
    or one task (#269). The row stays as the record: the sealed address,
    status and size. Audited by code, ids and counts only."""
    if (body.approval_id is None) == (body.task_id is None):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "one_filter")
    stmt = select(WebPage).where(
        WebPage.owner_id == principal.user_id, WebPage.status == "fetched"
    )
    if body.approval_id is not None:
        approval = db.get(Approval, body.approval_id)
        if approval is None or approval.owner_id != principal.user_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
        stmt = stmt.where(WebPage.approval_id == body.approval_id)
        target = Ref.of("approval", body.approval_id)
    else:
        task = db.get(Task, body.task_id)
        if task is None or task.owner_id != principal.user_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
        stmt = stmt.where(WebPage.task_id == body.task_id)
        target = Ref.of("task", task.id)
    rows = db.scalars(stmt.with_for_update()).all()
    count = web_research.purge(db, rows, datetime.now(UTC))
    if count:  # no entry when nothing was deleted
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="web.pages_purged",
            target=target,
            details={"pages": count, "reason": "owner"},
        )
    return PurgeOut(purged=count)
