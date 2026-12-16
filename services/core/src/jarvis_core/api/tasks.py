"""Tasks and their message threads (issue #28; posting messages is #29)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from jarvis_core import audit, orchestrator, verification
from jarvis_core.api.common import (
    Cursor,
    Limit,
    Page,
    Title,
    keyset_desc,
    not_found,
    page_of,
)
from jarvis_core.api.sources import SourceOut, links
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.db.models import Message, Task, TaskRun, UserSettings, Verification
from jarvis_guardian.dlp import Ref

router = APIRouter(
    prefix="/tasks", tags=["tasks"], dependencies=[Depends(require_principal)]
)

TaskStatus = Literal["open", "done", "cancelled"]


class TaskOut(BaseModel):
    """A task as the app sees it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    status: TaskStatus
    # Which CEO (or the Engineering department) works it (#132, #209).
    ceo: Literal["personal", "business", "engineering"] = "personal"
    created_at: datetime
    updated_at: datetime


class TaskIn(BaseModel):
    """Create a task."""

    title: Title


class TaskPatch(BaseModel):
    """Change a task's status."""

    status: TaskStatus


class ClaimOut(BaseModel):
    """One line of a result and the sources it cites, as app links (#57)."""

    ref: str
    sources: list[SourceOut]


class VerificationOut(BaseModel):
    """How the verification desk checked a result (#56): levels run, codes
    of any problems, and the confidence shown to the owner."""

    model_config = ConfigDict(from_attributes=True)

    stakes: Literal["low", "routine", "high"]
    passed: bool
    confidence: Literal["low", "medium", "high"]
    levels: list[dict[str, Any]]
    claims: list[ClaimOut] = []


class MessageOut(BaseModel):
    """One message in a thread. ``verification`` is set on results the
    verification desk checked."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    task_id: uuid.UUID | None
    role: Literal["user", "assistant", "system"]
    body: str
    created_at: datetime
    verification: VerificationOut | None = None
    # Routing (#59): the task this owner message started, when the router
    # handed it to the Personal CEO.
    started_task: uuid.UUID | None = None


def message_page(
    db: DbSession, owner_id: uuid.UUID, rows: list[Message], limit: int
) -> Page[MessageOut]:
    """A page of messages with their verifications (one extra query)."""
    page = Page[MessageOut].model_validate(page_of(rows, limit, MessageOut))
    ids = [m.id for m in page.items]
    rows_started = db.execute(
        select(Task.origin_message_id, Task.id).where(
            Task.owner_id == owner_id, Task.origin_message_id.in_(ids)
        )
    ).all()
    started = {origin: task_id for origin, task_id in rows_started}
    for item in page.items:
        item.started_task = started.get(item.id)
    found = verification.for_messages(db, owner_id, ids)
    cited = links(
        db,
        owner_id,
        (s for row in found.values() for c in row.claims for s in c["sources"]),
    )
    for item in page.items:
        row = found.get(item.id)
        if row is not None:
            item.verification = verification_out(row, cited)
    return page


def verification_out(row: Verification, cited: dict[str, SourceOut]) -> VerificationOut:
    """A desk run as the app shows it, its claims' sources as links
    (``cited``: from :func:`links` over the run's sources)."""
    return VerificationOut.model_validate(
        {
            "stakes": row.stakes,
            "passed": row.passed,
            "confidence": row.confidence,
            "levels": row.levels,
            "claims": [
                ClaimOut(ref=c["ref"], sources=[cited[s] for s in c["sources"]])
                for c in row.claims
            ],
        }
    )


def owned_task(db: DbSession, principal: CurrentPrincipal, task_id: uuid.UUID) -> Task:
    """The caller's task, or 404 (also for another owner's task)."""
    task = db.scalar(
        select(Task).where(Task.id == task_id, Task.owner_id == principal.user_id)
    )
    if task is None:
        raise not_found()
    return task


@router.get("")
def list_tasks(
    principal: CurrentPrincipal,
    db: DbSession,
    status_filter: Annotated[TaskStatus | None, Query(alias="status")] = None,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[TaskOut]:
    """The caller's tasks, newest first. ``status_filter`` narrows by status."""
    stmt = select(Task).where(Task.owner_id == principal.user_id)
    if status_filter:
        stmt = stmt.where(Task.status == status_filter)
    rows = list(db.scalars(keyset_desc(stmt, Task.created_at, Task.id, cursor, limit)))
    return Page[TaskOut].model_validate(page_of(rows, limit, TaskOut))


@router.post("", status_code=status.HTTP_201_CREATED)
def create_task(body: TaskIn, principal: CurrentPrincipal, db: DbSession) -> TaskOut:
    """Create a task. Audited by code (rule 5)."""
    task = Task(owner_id=principal.user_id, title=body.title.strip())
    db.add(task)
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="task.create",
        target=Ref.of("task", task.id),
    )
    db.refresh(task)
    return TaskOut.model_validate(task)


@router.get("/daily")
def get_daily_task(principal: CurrentPrincipal, db: DbSession) -> TaskOut | None:
    """The owner's Daily thread (checklist, briefs, nudges), or null before
    the first one is built. Read-only: never creates it. The app pins it in
    Chat and Tasks so the checklist is easy to find (Phase 12 slice 4)."""
    task_id = db.scalar(
        select(UserSettings.daily_task_id).where(
            UserSettings.owner_id == principal.user_id
        )
    )
    if task_id is None:
        return None
    task = db.scalar(
        select(Task).where(Task.id == task_id, Task.owner_id == principal.user_id)
    )
    return TaskOut.model_validate(task) if task is not None else None


@router.get("/{task_id}")
def get_task(task_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession) -> TaskOut:
    """One task."""
    return TaskOut.model_validate(owned_task(db, principal, task_id))


@router.patch("/{task_id}")
def update_task(
    task_id: uuid.UUID, body: TaskPatch, principal: CurrentPrincipal, db: DbSession
) -> TaskOut:
    """Change a task's status. Audited."""
    task = owned_task(db, principal, task_id)
    if task.status != body.status:
        old = task.status
        task.status = body.status
        db.flush()
        audit.append(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action="task.update",
            target=Ref.of("task", task.id),
            details={"status": {"from": old, "to": body.status}},
        )
        db.refresh(task)
    return TaskOut.model_validate(task)


@router.get("/{task_id}/messages")
def list_task_messages(
    task_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[MessageOut]:
    """A task's thread, newest first."""
    owned_task(db, principal, task_id)
    stmt = select(Message).where(
        Message.owner_id == principal.user_id, Message.task_id == task_id
    )
    rows = list(
        db.scalars(keyset_desc(stmt, Message.created_at, Message.id, cursor, limit))
    )
    return message_page(db, principal.user_id, rows, limit)


class TurnOut(BaseModel):
    """Where the task's latest turn stands, from the run itself (#361), not
    from message order: ``working`` while it runs; ``done`` when it ended
    with its answer; ``stopped`` when it ended early with a note (a refusal,
    say, or "not accepted"); ``failed`` when it broke. ``note`` is that
    note, in code's words."""

    state: Literal["working", "done", "stopped", "failed"]
    note: str | None = None


@router.get("/{task_id}/turn")
def task_turn(
    task_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> TurnOut:
    """The state of the task's latest turn.

    From the run's own outcome, set by code when it closed (#392), never
    from whichever message came last: a finished run can be followed by
    other system notes (an unanswered-message note, a released held item).
    A run closed before outcomes were recorded is ``done`` or ``failed``
    with no note. With no run at all, only the not-connected note ends the
    turn; anything else means a run is still to start.
    """
    owned_task(db, principal, task_id)
    run = db.scalar(
        select(TaskRun)
        .where(TaskRun.owner_id == principal.user_id, TaskRun.task_id == task_id)
        .order_by(TaskRun.started_at.desc())
        .limit(1)
    )
    if run is None:
        last = db.scalar(
            select(Message)
            .where(Message.owner_id == principal.user_id, Message.task_id == task_id)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )
        if last is not None and (last.role, last.body) == (
            "system",
            orchestrator.NOT_CONNECTED,
        ):
            return TurnOut(state="stopped", note=last.body)
        return TurnOut(state="working")
    if run.status == "running":
        return TurnOut(state="working")
    # The entity, not the column: bodies are decrypted on load.
    row = (
        db.scalar(
            select(Message).where(
                Message.owner_id == principal.user_id,
                Message.id == run.note_id,
                Message.role == "system",
            )
        )
        if run.note_id is not None
        else None
    )
    note = row.body if row is not None else None
    if run.status == "failed" or run.outcome == "failed":
        return TurnOut(state="failed", note=note)
    if run.outcome == "stopped":
        return TurnOut(state="stopped", note=note)
    return TurnOut(state="done")
