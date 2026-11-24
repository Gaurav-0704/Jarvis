"""Chat: the main thread and task threads (issues #29, #50).

Posting a message stores it, then the orchestrator produces the answer
(router model through the gateway), or a system note when the assistant
isn't connected, is paused, or is out of budget. Message text is user
data: it's never logged, and audit entries record only message ids.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel
from sqlalchemy import select

from jarvis_agents.gateway import Gateway
from jarvis_core import audit, orchestrator
from jarvis_core.api.common import Body, Cursor, Limit, Page, keyset_desc, page_of
from jarvis_core.api.tasks import MessageOut, owned_task
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.auth.service import Principal
from jarvis_core.db.models import Message

router = APIRouter(tags=["chat"], dependencies=[Depends(require_principal)])

NOT_CONNECTED = orchestrator.NOT_CONNECTED


def get_gateway(request: Request) -> Gateway[Any] | None:
    """The app's model gateway, or None when no model key is configured."""
    gateway: Gateway[Any] | None = getattr(request.app.state, "gateway", None)
    return gateway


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
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="chat.message",
        target=f"message:{mine.id}",
        details={"thread": f"task:{task_id}" if task_id else "main"},
    )
    # Commit before any model call: the owner's message is saved whatever
    # happens next, and no transaction (or the audit lock it holds) stays
    # open while the model runs. The spend guard writes in its own sessions.
    db.commit()
    replies = orchestrator.respond(
        db, principal, task_id=task_id, user_message=mine, gateway=gateway, now=now
    )
    for row in (mine, *replies):
        db.refresh(row)
    return Posted(messages=[MessageOut.model_validate(m) for m in (mine, *replies)])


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
    return Page[MessageOut].model_validate(page_of(rows, limit, MessageOut))


@router.post("/chat/messages", status_code=status.HTTP_201_CREATED)
def post_chat(
    body: MessageIn,
    principal: CurrentPrincipal,
    db: DbSession,
    gateway: Annotated[Gateway[Any] | None, Depends(get_gateway)],
) -> Posted:
    """Post to the main thread."""
    return _post(db, principal, body.body, None, gateway)


@router.post("/tasks/{task_id}/messages", status_code=status.HTTP_201_CREATED)
def post_task_message(
    task_id: uuid.UUID,
    body: MessageIn,
    principal: CurrentPrincipal,
    db: DbSession,
    gateway: Annotated[Gateway[Any] | None, Depends(get_gateway)],
) -> Posted:
    """Post to a task's thread."""
    owned_task(db, principal, task_id)
    return _post(db, principal, body.body, task_id, gateway)
