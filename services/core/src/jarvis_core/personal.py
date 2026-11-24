"""The Personal CEO's turn on a task (#51): plan, department work, L3 review.

Runs after the chat reply is sent (see :mod:`jarvis_core.api.chat`), in its
own database session. Until the job queue (#55) it runs in the API process.
Each run is a ``task_runs`` row: at most one is running per task, a message
that arrives mid-run gets one more pass from that run, and a run cut off by
a restart is marked failed at startup with a note in the task's thread.
Relative dates are read in the owner's time zone (a setting).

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
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import anyio.from_thread
from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents import departments, life_admin, personal_ceo
from jarvis_agents.departments import PERSONAL_CEO_ACTOR
from jarvis_agents.gateway import BudgetExceededError, Gateway, ProviderError
from jarvis_agents.life_admin import DepartmentResult
from jarvis_agents.output import AgentOutputError
from jarvis_agents.personal_ceo import Verdict
from jarvis_agents.thread import ThreadMessage
from jarvis_core import audit, commitments, gate
from jarvis_core.db.models import (
    DEFAULT_TIME_ZONE,
    Message,
    Task,
    TaskRun,
    UserSettings,
)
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
MAX_PASSES = 3
SYSTEM_ACTOR = "system"

NO_USABLE_RESULT = (
    "The Personal CEO couldn't get a usable answer for this task. "
    "Try adding detail and posting again."
)
NOT_ACCEPTED = (
    "The Personal CEO didn't accept the result, so nothing is shown. "
    "Try adding detail and posting again."
)
FAILED = "Something went wrong while working on this task. Try posting again."
ORPHANED = (
    "Work on this task was cut off by a restart, so it has no answer. "
    "Post again to retry."
)
SUGGESTIONS_HEADER = "Suggestions (none count until you accept them):"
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
            who = ""
            if item.direction is not None:
                arrow = "you to" if item.direction.value == "by_me" else "from"
                who = f" ({arrow} {item.who})"
            lines.append(f"- {item.kind.value.capitalize()}: {item.text}{who}{due}")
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


def _work(run: _Run, task: Task, today: date, time_zone: str) -> None:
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
                time_zone=time_zone,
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
            # Commitment items become suggestions for the owner to accept
            # (#52); same transaction as the message that shows them.
            commitments.suggest(
                run.db,
                owner_id=run.owner_id,
                task_id=run.task_id,
                items=result.items,
                actor=spec.actor,
            )
            run.db.commit()
            return
        if review.verdict is Verdict.REJECT:
            break
        notes = review.notes
    raise _Stop(NOT_ACCEPTED)


def claim_run(
    db: Session, *, owner_id: uuid.UUID, task_id: uuid.UUID
) -> uuid.UUID | None:
    """Start a run on ``task_id``, or join the one already running.

    In the caller's transaction. Returns the new run's id, which the caller
    hands to :func:`run_task` once committed. Returns None when a run is
    already active: it's flagged to take one more pass, so the new message
    is still answered, by that run.
    """
    for _ in range(2):
        run_id = db.scalar(
            pg_insert(TaskRun)
            .values(id=uuid.uuid4(), owner_id=owner_id, task_id=task_id)
            .on_conflict_do_nothing(
                index_elements=[TaskRun.task_id],
                index_where=text("status = 'running'"),
            )
            .returning(TaskRun.id)
        )
        if run_id is not None:
            return uuid.UUID(str(run_id))
        joined = db.scalar(
            update(TaskRun)
            .where(
                TaskRun.task_id == task_id,
                TaskRun.owner_id == owner_id,
                TaskRun.status == "running",
            )
            .values(rerun=True)
            .returning(TaskRun.id)
        )
        if joined is not None:
            return None
        # The active run finished in between: try to start a new one.
    msg = "could not start or join a run"
    raise RuntimeError(msg)


def _note(
    db: Session, owner_id: uuid.UUID, task_id: uuid.UUID, body: str, at: datetime
) -> None:
    db.add(
        Message(
            owner_id=owner_id, task_id=task_id, role="system", body=body, created_at=at
        )
    )


def _owner_today(db: Session, owner_id: uuid.UUID, now: datetime) -> tuple[date, str]:
    """Today's date in the owner's time zone, and the zone's name."""
    name = db.scalar(
        select(UserSettings.time_zone).where(UserSettings.owner_id == owner_id)
    )
    try:
        zone = ZoneInfo(name or DEFAULT_TIME_ZONE)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo(DEFAULT_TIME_ZONE)
    return now.astimezone(zone).date(), zone.key


def _one_pass(
    db: Session,
    gateway: Gateway[Any],
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    now: datetime,
) -> bool:
    """One CEO turn. False when the run should stop (task gone or closed,
    or a step stopped with a note)."""
    task = db.get(Task, task_id)
    if task is None or task.owner_id != owner_id or task.status != "open":
        return False
    today, zone = _owner_today(db, owner_id, now)
    run = _Run(db, gateway, task, now)
    try:
        _work(run, task, today, zone)
    except _Stop as stop:
        db.rollback()
        run.add("system", stop.note)
        db.commit()
        return False
    return True


def _start_pass(
    db: Session, run_id: uuid.UUID, owner_id: uuid.UUID, task_id: uuid.UUID
) -> bool:
    row = db.get(TaskRun, run_id, with_for_update=True)
    if (
        row is None
        or row.owner_id != owner_id
        or row.task_id != task_id
        or row.status != "running"
    ):
        db.rollback()
        return False
    row.passes += 1
    db.commit()
    return True


def _another_pass(db: Session, run_id: uuid.UUID, now: datetime) -> bool:
    """Take another pass if a message arrived during this one; otherwise
    finish the run. Under the row lock, so a message posted right now
    either sets ``rerun`` before this check or starts a new run after it."""
    row = db.get(TaskRun, run_id, with_for_update=True)
    if row is None:
        db.rollback()
        return False
    if row.rerun and row.passes < MAX_PASSES:
        row.rerun = False
        db.commit()
        return True
    row.status = "done"
    row.finished_at = now
    db.commit()
    return False


def _close(
    db: Session,
    run_id: uuid.UUID,
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    status: str,
    now: datetime,
) -> None:
    try:
        db.execute(
            update(TaskRun)
            .where(
                TaskRun.id == run_id,
                TaskRun.owner_id == owner_id,
                TaskRun.task_id == task_id,
                TaskRun.status == "running",
            )
            .values(status=status, finished_at=now)
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.error("task run not closed", extra={"run": str(run_id)})


def run_task(
    factory: sessionmaker[Session],
    gateway: Gateway[Any],
    *,
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    run_id: uuid.UUID,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Run ``run_id`` (from :func:`claim_run`) on ``task_id`` to the end.

    Never raises: it runs after the response is sent, so every outcome ends
    as a message in the task's thread. Only an open task owned by
    ``owner_id`` is worked on. A message that arrived during a pass gets
    one more pass, up to :data:`MAX_PASSES` in all.
    """
    with factory() as db:
        status = "done"
        try:
            while _start_pass(db, run_id, owner_id, task_id):
                if not _one_pass(db, gateway, owner_id, task_id, now()):
                    break
                if not _another_pass(db, run_id, now()):
                    break
        except Exception as exc:
            db.rollback()
            status = "failed"
            # Type only: database errors can carry row values in their text.
            logger.error(
                "personal task failed",
                extra={"task": f"task:{task_id}", "error": type(exc).__name__},
            )
            try:
                _note(db, owner_id, task_id, FAILED, now())
                db.commit()
            except Exception:
                db.rollback()
        finally:
            _close(db, run_id, owner_id, task_id, status, now())


def fail_orphaned_runs(
    factory: sessionmaker[Session],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    """At startup: runs still ``running`` were cut off by a restart. Mark
    each one failed, tell the owner in the task's thread, and audit it.

    Assumes one API process (true until the job queue, #55, which replaces
    this with leases). Returns how many runs were failed.
    """
    with factory() as db:
        orphans = list(
            db.scalars(select(TaskRun.id).where(TaskRun.status == "running"))
        )
    failed = 0
    for run_id in orphans:
        with factory() as db, db.begin():
            row = db.get(TaskRun, run_id, with_for_update=True)
            if row is None or row.status != "running":
                continue
            at = now()
            row.status = "failed"
            row.finished_at = at
            _note(db, row.owner_id, row.task_id, ORPHANED, at)
            audit.append(
                db,
                owner_id=row.owner_id,
                actor=SYSTEM_ACTOR,
                action="task.run.failed",
                target=f"task:{row.task_id}",
                details={"run": str(run_id), "reason": "restart"},
            )
            failed += 1
    if failed:
        logger.warning("orphaned task runs failed", extra={"count": failed})
    return failed
