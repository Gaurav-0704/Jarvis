"""Chat: the main thread and task threads (issues #29, #50, #51).

Posting a message stores it, then the orchestrator produces the answer
(router model through the gateway), or a system note when the assistant
isn't connected, is paused, or is out of budget. When the router hands
off, the Personal CEO works on the task after the response is sent, and
its answer lands in the task's thread. Message text is user data: it's
never logged, and audit entries record only message ids.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, Request, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents.gateway import Gateway
from jarvis_core import audit, orchestrator, personal
from jarvis_core.api.common import Body, Cursor, Limit, Page, keyset_desc
from jarvis_core.api.tasks import MessageOut, message_page, owned_task
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.auth.service import Principal
from jarvis_core.db.models import Message, Task
from jarvis_core.memory import extract as memory_extract
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref

router = APIRouter(tags=["chat"], dependencies=[Depends(require_principal)])

NOT_CONNECTED = orchestrator.NOT_CONNECTED


def get_gateway(request: Request) -> Gateway[Any] | None:
    """The app's model gateway, or None when no model key is configured."""
    gateway: Gateway[Any] | None = getattr(request.app.state, "gateway", None)
    return gateway


def get_session_factory(request: Request) -> sessionmaker[Session]:
    """The app's session factory, for work that outlives the request."""
    factory: sessionmaker[Session] = request.app.state.session_factory
    return factory


Factory = Annotated[sessionmaker[Session], Depends(get_session_factory)]


def queue_ceo_run(
    db: Session,
    background: BackgroundTasks,
    factory: sessionmaker[Session],
    gateway: Gateway[Any] | None,
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
) -> None:
    """Have the Personal CEO work on ``task_id`` once the response is sent.

    One active run per task: if one is running, it takes another pass
    instead. Commits the caller's transaction first, so the background run
    (its own session) sees everything this request wrote.
    """
    if gateway is None:
        return
    run_id = personal.claim_run(db, owner_id=owner_id, task_id=task_id)
    db.commit()
    if run_id is not None:
        background.add_task(
            personal.run_task,
            factory,
            gateway,
            owner_id=owner_id,
            task_id=task_id,
            run_id=run_id,
        )


class MessageIn(BaseModel):
    """A message from the owner."""

    body: Body


class Posted(BaseModel):
    """The stored message and the reply it produced (newest last)."""

    messages: list[MessageOut]


def _post(
    db: DbSession,
    principal: Principal,
    body: str,
    task_id: uuid.UUID | None,
    gateway: Gateway[Any] | None,
    background: BackgroundTasks,
    factory: sessionmaker[Session],
    settings: Settings,
) -> Posted:
    # Explicit, strictly increasing timestamps: now() is the transaction start,
    # so both rows would tie and the reply could sort before the message.
    now = datetime.now(UTC)
    mine = Message(
        owner_id=principal.user_id,
        task_id=task_id,
        role="user",
        body=body,
        created_at=now,
    )
    db.add(mine)
    db.flush()
    # "Remember that ...": the memory extractor reads this thread at once
    # (Phase 13.2a); otherwise it waits for the debounce (#662).
    memory_extract.on_owner_message(db, mine, settings)
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="chat.message",
        target=Ref.of("message", mine.id),
        details={"thread": Ref.of("task", task_id) if task_id else Ref("main")},
    )
    # Commit before any model call: the owner's message is saved whatever
    # happens next, and no transaction (or the audit lock it holds) stays
    # open while the model runs. The spend guard writes in its own sessions.
    db.commit()
    turn = orchestrator.respond(
        db, principal, task_id=task_id, user_message=mine, gateway=gateway, now=now
    )
    if turn.run_task is not None:
        queue_ceo_run(
            db, background, factory, gateway, principal.user_id, turn.run_task
        )
    db.commit()
    replies = turn.messages
    for row in (mine, *replies):
        db.refresh(row)
    out = [MessageOut.model_validate(m) for m in (mine, *replies)]
    # The task this message started, if any, so the app can link it at once
    # (#362), as message_page does for a loaded thread.
    out[0].started_task = db.scalar(
        select(Task.id).where(
            Task.owner_id == principal.user_id, Task.origin_message_id == mine.id
        )
    )
    return Posted(messages=out)


@router.get("/chat/messages")
def list_chat(
    principal: CurrentPrincipal,
    db: DbSession,
    cursor: Cursor = None,
    limit: Limit = 50,
) -> Page[MessageOut]:
    """The main thread, newest first."""
    stmt = select(Message).where(
        Message.owner_id == principal.user_id, Message.task_id.is_(None)
    )
    rows = list(
        db.scalars(keyset_desc(stmt, Message.created_at, Message.id, cursor, limit))
    )
    return message_page(db, principal.user_id, rows, limit)


@router.post("/chat/messages", status_code=status.HTTP_201_CREATED)
def post_chat(
    body: MessageIn,
    principal: CurrentPrincipal,
    db: DbSession,
    gateway: Annotated[Gateway[Any] | None, Depends(get_gateway)],
    background: BackgroundTasks,
    factory: Factory,
    settings: SettingsDep,
) -> Posted:
    """Post to the main thread."""
    return _post(db, principal, body.body, None, gateway, background, factory, settings)


@router.post("/tasks/{task_id}/messages", status_code=status.HTTP_201_CREATED)
def post_task_message(
    task_id: uuid.UUID,
    body: MessageIn,
    principal: CurrentPrincipal,
    db: DbSession,
    gateway: Annotated[Gateway[Any] | None, Depends(get_gateway)],
    background: BackgroundTasks,
    factory: Factory,
    settings: SettingsDep,
) -> Posted:
    """Post to a task's thread."""
    owned_task(db, principal, task_id)
    return _post(
        db, principal, body.body, task_id, gateway, background, factory, settings
    )
