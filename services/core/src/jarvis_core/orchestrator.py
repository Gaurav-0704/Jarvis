"""Orchestrator: turns an owner's chat message into the assistant's answer (#50).

Order for every message:

1. The owner's message is already stored (by the chat API).
2. The policy gate is asked whether the router may read the thread
   (``agent:router`` / ``chat.read``). The kill switch makes this a deny,
   so no model call happens while it's on.
3. The router model (through the gateway: DLP, spend guard, cost ledger)
   decides: reply in the thread, or hand off to the Personal CEO or the
   Business CEO (#132).
4. Service code stores the result. Agents never write to the database or
   the audit log. A hand-off from the main thread starts a task whose scope
   is fixed from the router's restatement of the request, and the task
   records the message it came from.
5. A hand-off (new task, or more work in an existing task's thread) is
   returned as ``Turn.run_task``; the chat API then has the Personal CEO
   pick it up after the reply is sent (:mod:`jarvis_core.personal`).

Every failure (budget, model unavailable, bad output) leaves the owner's
message saved and adds a plain system note. Message text is never logged.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import anyio.from_thread
from sqlalchemy import select
from sqlalchemy.orm import Session

from jarvis_agents.abilities import NONE_CONNECTED, fold
from jarvis_agents.board import is_board_request
from jarvis_agents.departments import Ceo
from jarvis_agents.gateway import BudgetExceededError, Gateway, ProviderError
from jarvis_agents.gateway import Message as ModelMessage
from jarvis_agents.output import AgentOutputError
from jarvis_agents.router import (
    MAX_HISTORY_MESSAGES,
    TASK_REPLY,
    Route,
    RouterDecision,
    route_message,
)
from jarvis_core import audit, gate
from jarvis_core.audit import ref
from jarvis_core.auth.service import Principal
from jarvis_core.db import sealed
from jarvis_core.db.models import (
    DEFAULT_ASSISTANT_NAME,
    GoogleConnection,
    Message,
    Person,
    Task,
    UserSettings,
)
from jarvis_core.google.client import GMAIL_READONLY
from jarvis_core.owner_time import owner_zone
from jarvis_core.thread_status import ACK_REPLY, is_ack, thread_status
from jarvis_guardian.dlp import Ref
from jarvis_guardian.policy import Decision

logger = logging.getLogger(__name__)

NOT_CONNECTED = (
    "The assistant isn't connected yet. Your message is saved and will be "
    "answered once agents are switched on."
)
PAUSED = (
    "The assistant is paused (kill switch is on). Your message is saved but "
    "won't be answered: send it again after you turn the kill switch off."
)
# For a run the kill switch stopped part-way (#328 review): the message was
# being worked on, so "won't be answered" would be wrong.
PAUSED_MID_RUN = (
    "Stopped: the kill switch was turned on, so this work didn't finish. Turn "
    "it off and send your message again to continue."
)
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
BOARD_REPLY = "Asking the board. Its view will show here, with sources."


def assistant_name(db: Session, owner_id: uuid.UUID) -> str:
    """The owner's name for the assistant (a user setting)."""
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


MAX_NAME_GROUPS = 300


def people_named(db: Session, owner_id: uuid.UUID, text: str) -> list[str]:
    """The owner's People names that ``text`` names, by keyed name hash on
    its word groups of one to three words (exact, owner-scoped, rule 10).
    The router then refuses a general answer about one of them (#639)."""
    words = [re.sub(r"'s$", "", w) for w in re.findall(r"[^\W\d_][\w'-]*", fold(text))]
    groups = sorted(
        {
            " ".join(words[i : i + n])
            for n in (1, 2, 3)
            for i in range(len(words) - n + 1)
        }
    )[:MAX_NAME_GROUPS]
    hashes = [h for g in groups for h in sealed.name_hashes(owner_id, g)]
    if not hashes:
        return []
    return [
        p.name
        for p in db.scalars(
            select(Person)
            .where(Person.owner_id == owner_id, Person.name_hash.in_(hashes))
            .limit(20)
        ).all()
    ]


class Clock:
    """Strictly increasing timestamps for the rows one turn writes."""

    def __init__(self, start: datetime) -> None:
        self._t = start

    def next(self) -> datetime:
        """A timestamp after every one handed out before."""
        self._t += timedelta(microseconds=1)
        return self._t


@dataclass
class Turn:
    """What one owner message produced.

    ``messages`` answer the thread the owner wrote in. ``run_task`` is the
    task the Personal CEO should now work on, if the router handed off.
    """

    messages: list[Message] = field(default_factory=list)
    run_task: uuid.UUID | None = None


def respond(
    db: Session,
    principal: Principal,
    *,
    task_id: uuid.UUID | None,
    user_message: Message,
    gateway: Gateway[Any] | None,
    now: datetime,
) -> Turn:
    """Produce and store the assistant's answer to ``user_message``."""
    owner_id = principal.user_id
    clock = Clock(now)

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
        return Turn([add("system", NOT_CONNECTED)])

    thread = Ref.of("task", task_id) if task_id else Ref("main")
    verdict = gate.check(
        db,
        owner_id=owner_id,
        actor=ROUTER_ACTOR,
        action="chat.read",
        target=Ref.of("thread", thread),
    )
    if verdict.decision is not Decision.ALLOW:
        return Turn([add("system", PAUSED)])

    if task_id is not None and is_board_request(user_message.body):
        # "Ask the board" in a business task (#141): code recognises the
        # exact request; no router call. The task's run does the rest.
        task = db.get(Task, task_id)
        if (
            task is not None
            and task.owner_id == owner_id
            and task.ceo == "business"
            and task.status == "open"  # a closed task gets no run (review M2)
        ):
            reply = add("assistant", BOARD_REPLY)
            audit.append(
                db,
                owner_id=owner_id,
                actor=ROUTER_ACTOR,
                action="agent.route",
                target=Ref.of("message", user_message.id),
                details={"route": "board", "thread": thread},
            )
            return Turn([reply], run_task=task_id)

    if task_id is not None:
        # A follow-up in an open task's thread goes to the task's CEO, which
        # sees the thread, its sources and its department, and whose answer
        # is verified. No plain router reply: the router sees only message
        # text, so it can't know what was verified or accepted (#324). The
        # acknowledgement carries a status line written by code. A short
        # "thanks" or "ok" gets that line and no run: it asks for nothing.
        task = db.get(Task, task_id)
        if task is not None and task.owner_id == owner_id and task.status == "open":
            ack = is_ack(user_message.body)
            status = thread_status(db, owner_id, task_id)
            first = ACK_REPLY if ack else TASK_REPLY
            reply = add("assistant", f"{first} {status}" if status else first)
            audit.append(
                db,
                owner_id=owner_id,
                actor=ROUTER_ACTOR,  # same as the router path (code decides here)
                action="agent.route",
                target=Ref.of("message", user_message.id),
                details={
                    "route": "task_ack" if ack else "task_followup",
                    "thread": thread,
                },
            )
            return Turn([reply], run_task=None if ack else task_id)

    name = assistant_name(db, owner_id)
    history = _history(db, owner_id, task_id)
    connected = connected_abilities(db, owner_id)
    zone = owner_zone(db, owner_id)
    known = people_named(db, owner_id, user_message.body)
    db.commit()  # hold no transaction open during the model call
    try:
        decision: RouterDecision = anyio.from_thread.run(
            _route,
            gateway,
            owner_id,
            name,
            history,
            connected,
            task_id is not None,
            now,
            zone,
            known,
        )
    except BudgetExceededError:
        return Turn([add("system", BUDGET_REACHED)])
    except ProviderError:
        return Turn([add("system", MODEL_UNAVAILABLE)])
    except AgentOutputError as exc:
        logger.warning("router output refused", extra={"reason": str(exc)})
        return Turn([add("system", NOT_UNDERSTOOD)])

    turn = Turn()
    written = turn.messages
    details: dict[str, Any] = {
        "route": decision.route.value,
        "thread": thread,
        "model_request_id": ref(decision.request_id),
    }
    if decision.needs:
        details["needs"] = list(decision.needs)  # answered "can't yet" (#81)
    if decision.general:
        details["general"] = True  # a general-knowledge answer (#616)
    if decision.claim_refused:
        # A plain reply claimed these abilities and was refused (#94).
        details["claim_refused"] = list(decision.claim_refused)
    if decision.route is Route.REPLY:
        written.append(add("assistant", decision.reply))
    elif task_id is not None:
        # In a task thread the task's scope is already fixed; the router
        # can't widen it. The CEO picks up the new message inside that scope.
        written.append(add("assistant", TASK_REPLY))
        turn.run_task = task_id
    else:
        task = Task(
            owner_id=owner_id,
            title=decision.task_title,
            scope=decision.scope,
            scope_kinds=list(decision.kinds),
            scope_people="\n".join(decision.people) or None,
            origin_message_id=user_message.id,
            # The router's hand-off picks the CEO (#132); fixed with the task.
            ceo=(decision.route.ceo or Ceo.PERSONAL).value,
        )
        db.add(task)
        db.flush()
        written.append(add("assistant", decision.reply, thread=None))
        # Opens the task's own thread; not part of this thread's answer.
        add("system", f"Task started. Scope: {decision.scope}", task.id)
        details["task"] = Ref.of("task", task.id)
        turn.run_task = task.id
    audit.append(
        db,
        owner_id=owner_id,
        actor=ROUTER_ACTOR,
        action="agent.route",
        target=Ref.of("message", user_message.id),
        details=details,
    )
    return turn


async def _route(
    gateway: Gateway[Any],
    owner_id: uuid.UUID,
    assistant_name: str,
    history: list[ModelMessage],
    connected: frozenset[str],
    in_task: bool = False,
    now: datetime | None = None,
    zone: ZoneInfo | None = None,
    known_people: Sequence[str] = (),
) -> RouterDecision:
    return await route_message(
        gateway,
        owner_id=owner_id,
        assistant_name=assistant_name,
        history=history,
        connected=connected,
        in_task=in_task,
        now=now,
        zone=zone,
        known_people=known_people,
    )


def connected_abilities(db: Session, owner_id: uuid.UUID) -> frozenset[str]:
    """The outside abilities this owner has connected (#94, #327, rule 10),
    read by code from their connections, never from a model.

    - ``email``: an active Google connection whose grant includes Gmail
      read-only. A connection that needs reconnecting doesn't count.
    - Never ``email_send`` (rule 3: drafts only), and never ``calendar``:
      the app-created calendar scope can't read the owner's calendar.
    """
    row = db.scalar(
        select(GoogleConnection).where(GoogleConnection.owner_id == owner_id)
    )
    if row is None or row.status != "active":
        return NONE_CONNECTED
    if GMAIL_READONLY not in row.scope.split():
        return NONE_CONNECTED
    return frozenset({"email"})
