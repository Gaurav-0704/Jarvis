"""Quick capture (#54): jot something down; it gets filed.

A capture is a source record. Posting one stores it, opens a task with a
fixed scope ("file what this says"), puts the text in the task's thread,
and has the Personal CEO work on it through the same path as chat: plan,
Life Admin, L3 review, suggestions the owner accepts. No router call is
needed: a capture is always for filing. Agents see the text as
``capture:<id>``, so whatever is extracted cites the capture.

The text is user data: never logged, and the audit entry holds ids only.
Every route needs a session and sees only the caller's captures. DLP runs
in the model gateway before any model call.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from jarvis_agents.gateway import Gateway
from jarvis_core import audit, orchestrator
from jarvis_core.api.chat import Factory, get_gateway, queue_ceo_run
from jarvis_core.api.common import (
    Body,
    Cursor,
    Limit,
    Page,
    keyset_desc,
    not_found,
    page_of,
)
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.db.models import Capture, Message, Task
from jarvis_guardian.dlp import Ref

router = APIRouter(
    prefix="/captures", tags=["captures"], dependencies=[Depends(require_principal)]
)

CAPTURE_SCOPE = (
    "File what this quick capture says: suggest the reminders, commitments, "
    "wants and dates in it, and nothing beyond it."
)
# The kinds the scope above names, enforced by the scope guard (#58, #60).
CAPTURE_KINDS = ["reminder", "commitment", "want", "date"]
TITLE_CHARS = 60


class CaptureIn(BaseModel):
    """Text to capture."""

    body: Body


class CaptureOut(BaseModel):
    """A stored capture and the task it opened."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    body: str
    task_id: uuid.UUID | None
    message_id: uuid.UUID | None
    created_at: datetime


def capture_title(body: str) -> str:
    """A short task title from the capture's first words."""
    words = " ".join(body.split())
    if len(words) <= TITLE_CHARS:
        return words
    return words[: TITLE_CHARS - 1].rstrip() + "\u2026"


@router.post("", status_code=status.HTTP_201_CREATED)
def create_capture(
    body: CaptureIn,
    principal: CurrentPrincipal,
    db: DbSession,
    background: BackgroundTasks,
    factory: Factory,
    gateway: Annotated[Gateway[Any] | None, Depends(get_gateway)],
) -> CaptureOut:
    """Capture text: store it, open its task, and have it filed."""
    owner_id = principal.user_id
    clock = orchestrator.Clock(datetime.now(UTC))  # strictly increasing
    task = Task(
        owner_id=owner_id,
        title=capture_title(body.body),
        scope=CAPTURE_SCOPE,
        scope_kinds=list(CAPTURE_KINDS),
    )
    db.add(task)
    db.flush()
    message = Message(
        owner_id=owner_id,
        task_id=task.id,
        role="user",
        body=body.body,
        created_at=clock.next(),
    )
    db.add(message)
    db.flush()
    task.origin_message_id = message.id
    capture = Capture(
        owner_id=owner_id, body=body.body, task_id=task.id, message_id=message.id
    )
    db.add(capture)
    db.flush()
    audit.append(
        db,
        owner_id=owner_id,
        actor=principal.actor,
        action="capture.create",
        target=Ref.of("capture", capture.id),
        details={
            "task": Ref.of("task", task.id),
            "message": Ref.of("message", message.id),
        },
    )
    if gateway is None:
        db.add(
            Message(
                owner_id=owner_id,
                task_id=task.id,
                role="system",
                body=orchestrator.NOT_CONNECTED,
                created_at=clock.next(),
            )
        )
    db.commit()
    queue_ceo_run(db, background, factory, gateway, owner_id, task.id)
    db.refresh(capture)
    return CaptureOut.model_validate(capture)


@router.get("")
def list_captures(
    principal: CurrentPrincipal,
    db: DbSession,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[CaptureOut]:
    """The caller's captures, newest first."""
    stmt = select(Capture).where(Capture.owner_id == principal.user_id)
    rows = list(
        db.scalars(keyset_desc(stmt, Capture.created_at, Capture.id, cursor, limit))
    )
    return Page[CaptureOut].model_validate(page_of(rows, limit, CaptureOut))


@router.get("/{capture_id}")
def get_capture(
    capture_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> CaptureOut:
    """One capture."""
    row = db.scalar(
        select(Capture).where(
            Capture.id == capture_id, Capture.owner_id == principal.user_id
        )
    )
    if row is None:
        raise not_found()
    return CaptureOut.model_validate(row)
