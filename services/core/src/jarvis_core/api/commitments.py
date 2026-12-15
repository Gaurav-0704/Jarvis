"""Commitments API (#52): list, edit, accept, complete, reopen, dismiss.

Reminders are commitments with direction ``self`` (#74); ``who`` is the
person a reminder is about, or empty. A promise (``by_me``, ``to_me``)
always has a ``who``.

Every route needs a session (router dependency) and sees only the
caller's rows; another owner's commitment is a 404, never a 403, so ids
can't be probed. Every change is audited by code with field names only;
the text of a commitment is the owner's data and stays out of the log.

Status moves:

* ``suggested`` -> ``open`` (accept) or ``dismissed``
* ``open`` -> ``done`` (complete) or ``dismissed``
* ``done`` -> ``open`` (reopen, #366): completed by mistake, or not over yet

Anything else is a 409. Only ``suggested`` and ``open`` rows can be edited.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator
from sqlalchemy import select

from jarvis_core import audit, people
from jarvis_core.api.common import Cursor, Limit, Page, keyset_desc, not_found, page_of
from jarvis_core.api.sources import SourceOut, links
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.auth.service import Principal
from jarvis_core.db.models import Commitment
from jarvis_guardian.dlp import Ref

router = APIRouter(
    prefix="/commitments",
    tags=["commitments"],
    dependencies=[Depends(require_principal)],
)

Status = Literal["suggested", "open", "done", "dismissed"]
Direction = Literal["by_me", "to_me", "self"]  # self: a reminder (#74)
Who = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
What = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
]

EDITABLE = ("suggested", "open")
MOVES: dict[str, tuple[tuple[str, ...], str]] = {
    "accept": (("suggested",), "open"),
    "complete": (("open",), "done"),
    "reopen": (("done",), "open"),
    "dismiss": (("suggested", "open"), "dismissed"),
}


class CommitmentOut(BaseModel):
    """A commitment as the app sees it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    who: str
    what: str
    due: date | None
    direction: Direction
    status: Status
    source_ref: str
    task_id: uuid.UUID | None
    possible_duplicate_of: uuid.UUID | None
    person_id: uuid.UUID | None
    source: SourceOut | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None


class CommitmentPatch(BaseModel):
    """Edit a commitment. Send only the fields to change; ``due: null``
    clears the date."""

    who: Who | None = None
    what: What | None = None
    due: date | None = None
    direction: Direction | None = None

    @model_validator(mode="after")
    def _something(self) -> CommitmentPatch:
        if not self.model_fields_set:
            msg = "nothing to change"
            raise ValueError(msg)
        for name in ("who", "what", "direction"):
            if name in self.model_fields_set and getattr(self, name) is None:
                msg = f"{name} can't be empty"
                raise ValueError(msg)
        return self


def commitment_out(db: DbSession, row: Commitment) -> CommitmentOut:
    """A commitment with its source link (#57)."""
    out = CommitmentOut.model_validate(row)
    out.source = links(db, row.owner_id, [row.source_ref])[row.source_ref]
    return out


def _owned(db: DbSession, principal: Principal, commitment_id: uuid.UUID) -> Commitment:
    row = db.scalar(
        select(Commitment)
        .where(Commitment.id == commitment_id, Commitment.owner_id == principal.user_id)
        .with_for_update()
    )
    if row is None:
        raise not_found()
    return row


def _conflict(current: str) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, f"not_allowed_when_{current}")


def _record(
    db: DbSession,
    principal: Principal,
    row: Commitment,
    action: str,
    details: dict[str, Any],
) -> CommitmentOut:
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action=f"commitment.{action}",
        target=Ref.of("commitment", row.id),
        details=details,
    )
    db.refresh(row)
    return commitment_out(db, row)


@router.get("")
def list_commitments(
    principal: CurrentPrincipal,
    db: DbSession,
    status_filter: Annotated[Status | None, Query(alias="status")] = None,
    direction: Direction | None = None,
    due_by: date | None = None,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[CommitmentOut]:
    """The caller's commitments, newest first, optionally by status and
    direction. ``due_by``: only those with a due date on or before it (the
    app's Today screen asks for what is due today or overdue)."""
    stmt = select(Commitment).where(Commitment.owner_id == principal.user_id)
    if status_filter:
        stmt = stmt.where(Commitment.status == status_filter)
    if direction:
        stmt = stmt.where(Commitment.direction == direction)
    if due_by is not None:
        stmt = stmt.where(Commitment.due.is_not(None), Commitment.due <= due_by)
    rows = list(
        db.scalars(
            keyset_desc(stmt, Commitment.created_at, Commitment.id, cursor, limit)
        )
    )
    page = Page[CommitmentOut].model_validate(page_of(rows, limit, CommitmentOut))
    found = links(db, principal.user_id, (r.source_ref for r in rows))
    for item in page.items:
        item.source = found[item.source_ref]
    return page


@router.get("/{commitment_id}")
def get_commitment(
    commitment_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> CommitmentOut:
    """One commitment."""
    return commitment_out(db, _owned(db, principal, commitment_id))


@router.patch("/{commitment_id}")
def edit_commitment(
    commitment_id: uuid.UUID,
    body: CommitmentPatch,
    principal: CurrentPrincipal,
    db: DbSession,
) -> CommitmentOut:
    """Edit who, what, due or direction. Audited (field names only)."""
    row = _owned(db, principal, commitment_id)
    if row.status not in EDITABLE:
        raise _conflict(row.status)
    changed = sorted(
        name
        for name in body.model_fields_set
        if getattr(row, name) != getattr(body, name)
    )
    if (body.direction or row.direction) != "self" and not (
        body.who if "who" in body.model_fields_set else row.who
    ):
        # A promise is with someone; only a reminder can name nobody (#74).
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "who_needed")
    for name in changed:
        setattr(row, name, getattr(body, name))
    if "who" in changed:  # the promise is now with someone else (#64 review)
        row.person_id = people.person_for(db, principal.user_id, row.who).id
    if not changed:
        return commitment_out(db, row)
    return _record(db, principal, row, "edit", {"fields": changed})


def _move(
    action: str, commitment_id: uuid.UUID, principal: Principal, db: DbSession
) -> CommitmentOut:
    allowed, to = MOVES[action]
    row = _owned(db, principal, commitment_id)
    if row.status not in allowed:
        raise _conflict(row.status)
    previous = row.status
    row.status = to
    if to == "done":
        row.completed_at = datetime.now(UTC)
    if action == "reopen":
        row.completed_at = None
    if to == "open":
        people.mark_known(db, row.person_id)  # the owner confirmed this person
    return _record(db, principal, row, action, {"from": previous, "to": to})


@router.post("/{commitment_id}/accept")
def accept_commitment(
    commitment_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> CommitmentOut:
    """Accept a suggestion: it becomes an open commitment."""
    return _move("accept", commitment_id, principal, db)


@router.post("/{commitment_id}/complete")
def complete_commitment(
    commitment_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> CommitmentOut:
    """Mark an open commitment done."""
    return _move("complete", commitment_id, principal, db)


@router.post("/{commitment_id}/reopen")
def reopen_commitment(
    commitment_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> CommitmentOut:
    """Reopen a done commitment (#366): it is open again."""
    return _move("reopen", commitment_id, principal, db)


@router.post("/{commitment_id}/dismiss")
def dismiss_commitment(
    commitment_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> CommitmentOut:
    """Dismiss a suggestion or an open commitment."""
    return _move("dismiss", commitment_id, principal, db)
