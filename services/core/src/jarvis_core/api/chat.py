"""Chat: the main thread and task threads (issue #29).

Until Phase 2 there is no assistant. Posting a message stores it and adds
one system reply saying so. There are no LLM calls. Message text is user
data: it's never logged, and the audit entry records only the message id.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel
from sqlalchemy import select

from jarvis_core import audit
from jarvis_core.api.common import Body, Cursor, Limit, Page, keyset_desc, page_of
from jarvis_core.api.tasks import MessageOut, owned_task
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.auth.service import Principal
from jarvis_core.db.models import Message

router = APIRouter(tags=["chat"], dependencies=[Depends(require_principal)])

NOT_CONNECTED = (
    "The assistant isn't connected yet. Your message is saved and will be "
    "answered once agents are switched on."
)


class MessageIn(BaseModel):
    """A message from the owner."""

    body: Body


class Posted(BaseModel):
    """The stored message and the reply it produced (newest last)."""

    messages: list[MessageOut]


def _post(
    db: DbSession, principal: Principal, body: str, task_id: uuid.UUID | None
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
    reply = Message(
        owner_id=principal.user_id,
        task_id=task_id,
        role="system",
        body=NOT_CONNECTED,
        created_at=now + timedelta(microseconds=1),
    )
    db.add(reply)
    db.flush()
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="chat.message",
        target=f"message:{mine.id}",
        details={"thread": f"task:{task_id}" if task_id else "main"},
    )
    db.refresh(mine)
    db.refresh(reply)
    return Posted(messages=[MessageOut.model_validate(m) for m in (mine, reply)])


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
def post_chat(body: MessageIn, principal: CurrentPrincipal, db: DbSession) -> Posted:
    """Post to the main thread."""
    return _post(db, principal, body.body, None)


@router.post("/tasks/{task_id}/messages", status_code=status.HTTP_201_CREATED)
def post_task_message(
    task_id: uuid.UUID, body: MessageIn, principal: CurrentPrincipal, db: DbSession
) -> Posted:
    """Post to a task's thread."""
    owned_task(db, principal, task_id)
    return _post(db, principal, body.body, task_id)
