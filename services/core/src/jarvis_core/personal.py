"""The Personal CEO's turn on a task (#51): plan, department work, L3 review.

Runs after the chat reply is sent (see :mod:`jarvis_core.api.chat`), in its
own database session. Until the job queue (#55) it runs in the API process
and is lost if the process stops mid-run; the task then simply has no
answer yet and the owner can post again.

Order, for one task:

1. The CEO plans (gate check ``agent:personal_ceo`` / ``task.read``). It
   either answers itself (a question for the owner) or names a department.
   A department is activated only then: on demand, for this task.
2. The department works the brief (gate check with its own actor).
3. The CEO reviews the result (L3). ``accept`` shows it to the owner;
   ``revise`` sends it back once (:data:`MAX_REVISIONS`, in code);
   ``reject``, or a second ``revise``, ends with a plain note.

The kill switch is checked before every model call, so turning it on stops
a run at the next step. No transaction stays open during a model call.
Every step is audited by this code with ids, counts, verdicts and prompt
versions only; prompts, results and message text are never logged.

Results are suggestions. Nothing is saved as a commitment or reminder
until the owner accepts it (#52, #59).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Coroutine
from datetime import UTC, date, datetime
from functools import partial
from typing import Any

import anyio.from_thread
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents import departments, life_admin, personal_ceo
from jarvis_agents.departments import PERSONAL_CEO_ACTOR
from jarvis_agents.gateway import BudgetExceededError, Gateway, ProviderError
from jarvis_agents.life_admin import DepartmentResult
from jarvis_agents.output import AgentOutputError
from jarvis_agents.personal_ceo import Verdict
from jarvis_agents.thread import ThreadMessage
from jarvis_core import audit, gate
from jarvis_core.db.models import Message, Task
from jarvis_core.orchestrator import (
    BUDGET_REACHED,
    MODEL_UNAVAILABLE,
    PAUSED,
    Clock,
    assistant_name,
)
from jarvis_guardian.policy import Decision

logger = logging.getLogger(__name__)

MAX_REVISIONS = 1

NO_USABLE_RESULT = (
    "The Personal CEO couldn't get a usable answer for this task. "
    "Try adding detail and posting again."
)
NOT_ACCEPTED = (
    "The Personal CEO didn't accept the result, so nothing is shown. "
    "Try adding detail and posting again."
)
FAILED = "Something went wrong while working on this task. Try posting again."
SUGGESTIONS_HEADER = "Suggestions (nothing is saved until you accept it):"
QUESTIONS_HEADER = "Questions for you:"


class _Stop(Exception):  # noqa: N818 - control flow, not an error
    """End the run early; ``note`` is the system message to leave."""

    def __init__(self, note: str) -> None:
        super().__init__(note)
        self.note = note


def render_result(reply: str, result: DepartmentResult) -> str:
    """The accepted result as the owner sees it. Built by code, after L3,
    so nothing can change between the CEO's review and the owner."""
    lines = [reply]
    if result.items:
        lines += ["", SUGGESTIONS_HEADER]
        for item in result.items:
            due = f" (by {item.due.isoformat()})" if item.due else ""
            lines.append(f"- {item.kind.value.capitalize()}: {item.text}{due}")
    if result.questions:
        lines += ["", QUESTIONS_HEADER]
        lines += [f"- {q}" for q in result.questions]
    return "\n".join(lines)


def _thread(db: Session, task: Task) -> list[ThreadMessage]:
    """The task's owner and assistant messages, oldest first, with the
    chat message the task started from at the front."""
    rows = list(
        db.scalars(
            select(Message)
            .where(
                Message.owner_id == task.owner_id,
                Message.task_id == task.id,
                Message.role.in_(("user", "assistant")),
            )
            .order_by(Message.created_at, Message.id)
        ).all()
    )
    if task.origin_message_id is not None:
        origin = db.get(Message, task.origin_message_id)
        if origin is not None and origin.owner_id == task.owner_id:
            rows.insert(0, origin)
    return [
        ThreadMessage(
            source_id=f"message:{m.id}",
            role="user" if m.role == "user" else "assistant",
            text=m.body,
        )
        for m in rows
    ]


class _Run:
    """One CEO turn on one task."""

    def __init__(
        self, db: Session, gateway: Gateway[Any], task: Task, now: datetime
    ) -> None:
        self.db = db
        self.gateway = gateway
        self.owner_id = task.owner_id
        self.task_id = task.id
        self.target = f"task:{task.id}"
        self.clock = Clock(now)

    def add(self, role: str, body: str) -> None:
        self.db.add(
            Message(
                owner_id=self.owner_id,
                task_id=self.task_id,
                role=role,
                body=body,
                created_at=self.clock.next(),
            )
        )
        self.db.flush()

    def record(self, actor: str, action: str, details: dict[str, Any]) -> None:
        audit.append(
            self.db,
            owner_id=self.owner_id,
            actor=actor,
            action=action,
            target=self.target,
            details=details,
        )
        self.db.commit()

    def call[T](self, actor: str, fn: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Gate check for ``actor``, then one model call with no open
        transaction. Failures become a :class:`_Stop` with a plain note."""
        verdict = gate.check(
            self.db,
            owner_id=self.owner_id,
            actor=actor,
            action="task.read",
            target=self.target,
        )
        if verdict.decision is not Decision.ALLOW:
            raise _Stop(PAUSED)
        self.db.commit()
        try:
            return anyio.from_thread.run(fn)
        except BudgetExceededError:
            raise _Stop(BUDGET_REACHED) from None
        except ProviderError:
            raise _Stop(MODEL_UNAVAILABLE) from None
        except AgentOutputError as exc:
            logger.warning(
                "agent output refused", extra={"actor": actor, "reason": str(exc)}
            )
            raise _Stop(NO_USABLE_RESULT) from None


def _work(run: _Run, task: Task, today: date) -> None:
    name = assistant_name(run.db, run.owner_id)
    scope = task.scope or task.title
    thread = _thread(run.db, task)
    if not any(m.role == "user" for m in thread):
        return  # nothing from the owner to work on

    plan = run.call(
        PERSONAL_CEO_ACTOR,
        partial(
            personal_ceo.plan_task,
            run.gateway,
            owner_id=run.owner_id,
            assistant_name=name,
            scope=scope,
            thread=thread,
        ),
    )
    run.add("assistant", plan.reply)
    run.record(
        PERSONAL_CEO_ACTOR,
        "agent.plan",
        {
            "department": plan.department.value if plan.department else "none",
            "prompt": plan.prompt_ref,
            "model_request_id": str(plan.request_id),
        },
    )
    if plan.department is None:
        return

    spec = departments.spec(plan.department)
    notes = ""
    for round_no in range(MAX_REVISIONS + 1):
        result = run.call(
            spec.actor,
            partial(
                life_admin.run,
                run.gateway,
                owner_id=run.owner_id,
                assistant_name=name,
                scope=scope,
                brief=plan.brief,
                thread=thread,
                today=today,
                notes=notes,
            ),
        )
        run.record(
            spec.actor,
            "agent.work",
            {
                "round": round_no,
                "prompt": result.prompt_ref,
                "model_request_id": str(result.request_id),
                "items": len(result.items),
                "questions": len(result.questions),
                "kinds": sorted({i.kind.value for i in result.items}),
            },
        )
        review = run.call(
            spec.ceo_actor,
            partial(
                personal_ceo.review_result,
                run.gateway,
                owner_id=run.owner_id,
                assistant_name=name,
                scope=scope,
                brief=plan.brief,
                thread=thread,
                result=result,
            ),
        )
        run.record(
            spec.ceo_actor,
            "agent.review",
            {
                "round": round_no,
                "level": "L3",
                "verdict": review.verdict.value,
                "prompt": review.prompt_ref,
                "model_request_id": str(review.request_id),
            },
        )
        if review.verdict is Verdict.ACCEPT:
            run.add("assistant", render_result(review.reply, result))
            run.db.commit()
            return
        if review.verdict is Verdict.REJECT:
            break
        notes = review.notes
    raise _Stop(NOT_ACCEPTED)


def run_task(
    factory: sessionmaker[Session],
    gateway: Gateway[Any],
    *,
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """The Personal CEO's turn on ``task_id``. Never raises: it runs after
    the response is sent, so every outcome ends as a message in the task's
    thread. Only an open task owned by ``owner_id`` is worked on."""
    with factory() as db:
        task = db.get(Task, task_id)
        if task is None or task.owner_id != owner_id or task.status != "open":
            return
        started = now()
        run = _Run(db, gateway, task, started)
        try:
            _work(run, task, started.date())
        except _Stop as stop:
            db.rollback()
            run.add("system", stop.note)
            db.commit()
        except Exception as exc:
            db.rollback()
            # Type only: database errors can carry row values in their text.
            logger.error(
                "personal task failed",
                extra={"task": f"task:{task_id}", "error": type(exc).__name__},
            )
            try:
                run.add("system", FAILED)
                db.commit()
            except Exception:
                db.rollback()
