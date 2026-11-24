"""Orchestrator: turns an owner's chat message into the assistant's answer (#50).

Order for every message:

1. The owner's message is already stored (by the chat API).
2. The policy gate is asked whether the router may read the thread
   (``agent:router`` / ``chat.read``). The kill switch makes this a deny,
   so no model call happens while it's on.
3. The router model (through the gateway: DLP, spend guard, cost ledger)
   decides: reply in the thread, or hand off to the Personal CEO.
4. Service code stores the result. Agents never write to the database or
   the audit log. A hand-off from the main thread starts a task whose scope
   is fixed from the router's restatement of the request, and the task
   records the message it came from.

Every failure (budget, model unavailable, bad output) leaves the owner's
message saved and adds a plain system note. Message text is never logged.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

import anyio.from_thread
from sqlalchemy import select
from sqlalchemy.orm import Session

from jarvis_agents.gateway import BudgetExceededError, Gateway, ProviderError
from jarvis_agents.gateway import Message as ModelMessage
from jarvis_agents.router import (
    MAX_HISTORY_MESSAGES,
    Route,
    RouterDecision,
    RouterOutputError,
    route_message,
)
from jarvis_core import audit, gate
from jarvis_core.auth.service import Principal
from jarvis_core.db.models import DEFAULT_ASSISTANT_NAME, Message, Task, UserSettings
from jarvis_guardian.policy import Decision

logger = logging.getLogger(__name__)

NOT_CONNECTED = (
    "The assistant isn't connected yet. Your message is saved and will be "
    "answered once agents are switched on."
)
PAUSED = "The assistant is paused (kill switch is on). Your message is saved."
BUDGET_REACHED = (
    "The model budget is used up for now. Your message is saved. "
    "You can see spend in Settings."
)
MODEL_UNAVAILABLE = (
    "The assistant couldn't reach its model. Your message is saved; "
    "try again in a moment."
)
NOT_UNDERSTOOD = (
    "The assistant couldn't work out where this goes. Your message is saved; "
    "try rephrasing it."
)

ROUTER_ACTOR = "agent:router"


def _assistant_name(db: Session, owner_id: uuid.UUID) -> str:
    name = db.scalar(
        select(UserSettings.assistant_name).where(UserSettings.owner_id == owner_id)
    )
    return name or DEFAULT_ASSISTANT_NAME


def _history(
    db: Session, owner_id: uuid.UUID, task_id: uuid.UUID | None
) -> list[ModelMessage]:
    """The thread's recent owner and assistant messages, oldest first."""
    rows = db.scalars(
        select(Message)
        .where(
            Message.owner_id == owner_id,
            Message.task_id.is_(None)
            if task_id is None
            else Message.task_id == task_id,
            Message.role.in_(("user", "assistant")),
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(MAX_HISTORY_MESSAGES)
    ).all()
    return [
        ModelMessage(role="user" if m.role == "user" else "assistant", content=m.body)
        for m in reversed(rows)
    ]


class _Clock:
    """Strictly increasing timestamps for the rows this turn writes."""

    def __init__(self, start: datetime) -> None:
        self._t = start

    def next(self) -> datetime:
        self._t += timedelta(microseconds=1)
        return self._t


def respond(
    db: Session,
    principal: Principal,
    *,
    task_id: uuid.UUID | None,
    user_message: Message,
    gateway: Gateway[Any] | None,
    now: datetime,
) -> list[Message]:
    """Produce and store the assistant's answer to ``user_message``."""
    owner_id = principal.user_id
    clock = _Clock(now)

    def add(role: str, body: str, thread: uuid.UUID | None = task_id) -> Message:
        row = Message(
            owner_id=owner_id,
            task_id=thread,
            role=role,
            body=body,
            created_at=clock.next(),
        )
        db.add(row)
        db.flush()
        return row

    if gateway is None:
        return [add("system", NOT_CONNECTED)]

    thread = f"task:{task_id}" if task_id else "main"
    verdict = gate.check(
        db,
        owner_id=owner_id,
        actor=ROUTER_ACTOR,
        action="chat.read",
        target=f"thread:{thread}",
    )
    if verdict.decision is not Decision.ALLOW:
        return [add("system", PAUSED)]

    name = _assistant_name(db, owner_id)
    history = _history(db, owner_id, task_id)
    db.commit()  # hold no transaction open during the model call
    try:
        decision: RouterDecision = anyio.from_thread.run(
            _route, gateway, owner_id, name, history
        )
    except BudgetExceededError:
        return [add("system", BUDGET_REACHED)]
    except ProviderError:
        return [add("system", MODEL_UNAVAILABLE)]
    except RouterOutputError as exc:
        logger.warning("router output refused", extra={"reason": str(exc)})
        return [add("system", NOT_UNDERSTOOD)]

    written: list[Message] = []
    details: dict[str, Any] = {
        "route": decision.route.value,
        "thread": thread,
        "model_request_id": str(decision.request_id),
    }
    if decision.route is Route.REPLY or task_id is not None:
        # In a task thread the task's scope is already fixed; the router
        # can't widen it, so a hand-off there is just the reply.
        written.append(add("assistant", decision.reply))
    else:
        task = Task(
            owner_id=owner_id,
            title=decision.task_title,
            scope=decision.scope,
            origin_message_id=user_message.id,
        )
        db.add(task)
        db.flush()
        written.append(add("assistant", decision.reply, thread=None))
        # Opens the task's own thread; not part of this thread's answer.
        add("system", f"Task started. Scope: {decision.scope}", task.id)
        details["task"] = f"task:{task.id}"
    audit.append(
        db,
        owner_id=owner_id,
        actor=ROUTER_ACTOR,
        action="agent.route",
        target=f"message:{user_message.id}",
        details=details,
    )
    return written


async def _route(
    gateway: Gateway[Any],
    owner_id: uuid.UUID,
    assistant_name: str,
    history: list[ModelMessage],
) -> RouterDecision:
    return await route_message(
        gateway, owner_id=owner_id, assistant_name=assistant_name, history=history
    )
