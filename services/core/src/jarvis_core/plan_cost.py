"""What a turn may spend, said up front; ask first above the owner's amount
(ADR 0043 D4, #419, slice a).

After the CEO plans a department turn, code works out the most the rest of
the turn can spend on model calls: every round (department, verifier, CEO
review, up to ``MAX_REVISIONS`` revisions), each priced at its role's output
cap for the largest input it can get. A model never states this number.

* **Every plan says it.** The plan message ends with a code-written line,
  "Model budget: up to $X of $Y left today."
* **Above the owner's amount, it asks first.** The turn stops before the
  department runs and stores a :class:`PlanConfirmation`: the checked plan,
  the estimate, and a single-use id bound to this owner, task and turn. The
  app's "Go ahead" sends that id (:mod:`jarvis_core.api.plan_confirm`).
* **The confirmed amount is a hard cap.** The resumed turn holds exactly the
  estimate as a budget envelope and runs through a capped gateway view: a
  call that doesn't fit what is left is refused, and the turn stops with
  the budget note. It is never topped up from the daily budget.

Nothing here spends money outside the model budget, and nothing leaves the
system (rules 1 and 2).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from jarvis_agents import departments, prompts
from jarvis_agents.departments import Ceo, Department
from jarvis_agents.gateway import Gateway
from jarvis_agents.personal_ceo import MAX_REPLY_CHARS
from jarvis_agents.roles import Role
from jarvis_agents.thread import ThreadMessage
from jarvis_agents.thread import render as threads_render
from jarvis_core.db.models import Message, PlanConfirmation, Task, UserSettings
from jarvis_core.llm.spend import DbSpendGuard, current_spend

# Gaurav chose option A on 2026-12-07 (ADR 0043, decided question 1): a
# department turn can cost up to about $0.74 at worst, so $0.25 would pause
# nearly every turn. NULL in settings means this default.
DEFAULT_CONFIRM_ABOVE_USD = Decimal("1.00")
CONFIRM_TTL = timedelta(minutes=15)
CENTS = Decimal("0.01")

# Inputs a round can carry that aren't known when the turn is planned, as
# bytes (the token estimate counts bytes): revision notes, capped by code at
# NOTES_MAX_BYTES (:func:`cap_notes`), and the department's result, at most
# its output cap at BYTES_PER_OUTPUT_TOKEN (JSON-escaped non-ASCII text runs
# about 6 bytes a token), quoted to the verifier and the CEO review. Known
# extra input (inbox facts, read pages) is passed in.
NOTES_MAX_BYTES = 4_000
NOTES_PAD = NOTES_MAX_BYTES
BYTES_PER_OUTPUT_TOKEN = 6
NOTES_CUT = " [notes cut]"
# A confirmed turn's thread also has the plan's reply (code-clamped to
# MAX_REPLY_CHARS, at most 4 bytes a character in UTF-8) and the
# code-written lines after it (not-verified mark, budget line, message
# refs): every call of the resumed turn carries them.
UTF8_MAX_BYTES = 4
RESUME_LINES_BYTES = 1_024

REVIEW_PROMPTS = {
    Ceo.PERSONAL: "personal_ceo_review",
    Ceo.BUSINESS: "business_ceo_review",
}

PAUSED = (
    "This needs up to ${estimate} of model budget, more than the ${limit} "
    "you set for asking first. Tap Go ahead to run it, or post again to "
    "change the request. Nothing has run yet."
)
BUDGET_PREFIX = "Model budget:"


@dataclass(frozen=True)
class Resumed:
    """A confirmed plan: run exactly this, within ``estimate_usd``, of
    which ``board_usd`` is the Board's share (0: no Board was asked)."""

    confirmation_id: uuid.UUID
    department: Department
    brief: str
    estimate_usd: Decimal
    board_usd: Decimal = Decimal(0)

    @property
    def work_usd(self) -> Decimal:
        """The department rounds' hard cap."""
        return self.estimate_usd - self.board_usd


def cap_notes(text: str) -> str:
    """Revision notes as the next round gets them: at most
    ``NOTES_MAX_BYTES`` in UTF-8, cut on a character with a marker, so
    the estimate's pad for them holds (verifier notes join one per claim)."""
    raw = text.encode()
    if len(raw) <= NOTES_MAX_BYTES:
        return text
    keep = raw[: NOTES_MAX_BYTES - len(NOTES_CUT.encode())]
    return keep.decode(errors="ignore") + NOTES_CUT


def dollars(amount: Decimal, rounding: str = ROUND_CEILING) -> str:
    """To the cent; rounded up by default, so the owner never sees less
    than a cap. What is left is rounded down, never shown as more."""
    return str(amount.quantize(CENTS, rounding=rounding))


def threshold_usd(db: Session, owner_id: uuid.UUID) -> Decimal:
    """The owner's ask-first amount, or the default."""
    value = db.scalar(
        select(UserSettings.confirm_above_usd).where(UserSettings.owner_id == owner_id)
    )
    return DEFAULT_CONFIRM_ABOVE_USD if value is None else value


def left_today_usd(
    db: Session, gateway: Gateway[Any], owner_id: uuid.UUID, now: datetime
) -> Decimal | None:
    """Model budget left today (and this month, whichever is less), or None
    when the guard isn't the database one (tests with a fake guard)."""
    guard = gateway.spend_guard
    if not isinstance(guard, DbSpendGuard):
        return None
    periods = current_spend(db, owner_id, guard.limits, now)
    return max(Decimal(0), min(p.remaining_usd for p in periods))


def budget_line(estimate: Decimal | None, left: Decimal | None) -> str:
    """The code-written line every plan message ends with."""
    shown = None if left is None else dollars(left, ROUND_FLOOR)
    if estimate is None:
        tail = f" (${shown} left today)" if shown is not None else ""
        return f"{BUDGET_PREFIX} nothing more for this reply{tail}."
    tail = f" of ${shown} left today" if shown is not None else ""
    return f"{BUDGET_PREFIX} up to ${dollars(estimate)}{tail}."


def turn_estimate_usd(
    gateway: Gateway[Any],
    *,
    ceo: Ceo,
    department: Department,
    scope: str,
    brief: str,
    thread: Sequence[ThreadMessage],
    rounds: int,
    extra: str = "",
) -> Decimal:
    """The most the rest of a planned turn can spend: ``rounds`` rounds of
    department, verifier and CEO review, each
    at its role's worst case for the largest input it can get. ``extra`` is
    other input the department gets: inbox facts or the task's read pages."""
    spec = departments.spec(department)
    thread_text = threads_render(thread)
    result_pad = "x" * (gateway.output_cap(Role.DEPARTMENT) * BYTES_PER_OUTPUT_TOKEN)
    shared = scope + brief + thread_text + resume_pad() + extra
    department_in = prompts.load(spec.prompt).text + shared + "x" * NOTES_PAD
    verifier_in = prompts.load("verifier").text + shared + result_pad
    review_in = prompts.load(REVIEW_PROMPTS[ceo]).text + shared + result_pad
    # Personal and Business results are routine stakes (they never become
    # approvals), so the desk calls the routine verifier tier.
    verifier = gateway.worst_case_usd(Role.VERIFIER, verifier_in)
    one_round = (
        gateway.worst_case_usd(Role.DEPARTMENT, department_in)
        + verifier
        + gateway.worst_case_usd(Role.CEO, review_in)
    )
    return one_round * rounds


def resume_pad() -> str:
    """What a confirmed turn's thread has that the planned one didn't."""
    return "x" * (MAX_REPLY_CHARS * UTF8_MAX_BYTES + RESUME_LINES_BYTES)


def last_owner_message(db: Session, task: Task) -> uuid.UUID | None:
    """The newest owner message on the task (or the chat message it
    started from): what a plan made now has seen."""
    found = db.scalar(
        select(Message.id)
        .where(
            Message.owner_id == task.owner_id,
            Message.task_id == task.id,
            Message.role == "user",
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(1)
    )
    return found if found is not None else task.origin_message_id


def newer_owner_message(db: Session, row: PlanConfirmation) -> bool:
    """Whether an owner message the plan didn't see is on the task: one
    other than the seen message, at or after its time (ties count as newer,
    so a race refuses). No seen message recorded: treated as newer."""
    if row.seen_message_id is None:
        return True
    seen_at = (
        select(Message.created_at)
        .where(Message.id == row.seen_message_id)
        .scalar_subquery()
    )
    found = db.scalar(
        select(Message.id)
        .where(
            Message.owner_id == row.owner_id,
            Message.task_id == row.task_id,
            Message.role == "user",
            Message.id != row.seen_message_id,
            Message.created_at >= func.coalesce(seen_at, func.now()),
        )
        .limit(1)
    )
    return found is not None


def supersede_open(
    db: Session, owner_id: uuid.UUID, task_id: uuid.UUID, now: datetime
) -> int:
    """A new turn replaces any pause still waiting on this task: its id can
    no longer be confirmed (``other_turn``). Returns how many."""
    result = db.execute(
        update(PlanConfirmation)
        .where(
            PlanConfirmation.owner_id == owner_id,
            PlanConfirmation.task_id == task_id,
            PlanConfirmation.status == "pending",
        )
        .values(status="superseded", decided_at=now)
    )
    return int(getattr(result, "rowcount", 0) or 0)


def take_confirmed(
    db: Session, owner_id: uuid.UUID, task_id: uuid.UUID, now: datetime
) -> Resumed | None:
    """The confirmed plan waiting for this task's run, marked consumed so it
    runs once. Locked, so two passes can't both take it."""
    row = db.scalar(
        select(PlanConfirmation)
        .where(
            PlanConfirmation.owner_id == owner_id,
            PlanConfirmation.task_id == task_id,
            PlanConfirmation.status == "confirmed",
        )
        .with_for_update()
    )
    if row is None:
        return None
    row.status = "consumed"
    data = json.loads(row.plan)
    return Resumed(
        confirmation_id=row.id,
        department=Department(data["department"]),
        brief=str(data["brief"]),
        estimate_usd=row.estimate_usd,
        board_usd=row.board_usd,
    )


def has_confirmed(db: Session, owner_id: uuid.UUID, task_id: uuid.UUID) -> bool:
    """Whether a confirmed plan is waiting for this task's run."""
    found = db.scalar(
        select(PlanConfirmation.id).where(
            PlanConfirmation.owner_id == owner_id,
            PlanConfirmation.task_id == task_id,
            PlanConfirmation.status == "confirmed",
        )
    )
    return found is not None


def new_pause(
    db: Session,
    *,
    task: Task,
    run_id: uuid.UUID | None,
    department: Department,
    brief: str,
    estimate: Decimal,
    now: datetime,
    seen_message_id: uuid.UUID | None,
    board_usd: Decimal = Decimal(0),
) -> PlanConfirmation:
    """Store a paused plan. Any older pending one is superseded first, so
    at most one id per task can be confirmed. It expires CONFIRM_TTL after
    now in database time, the clock the confirm checks it against."""
    supersede_open(db, task.owner_id, task.id, now)
    row = PlanConfirmation(
        id=uuid.uuid4(),
        owner_id=task.owner_id,
        task_id=task.id,
        run_id=run_id,
        status="pending",
        plan=json.dumps({"department": department.value, "brief": brief}),
        estimate_usd=estimate,
        board_usd=board_usd,
        seen_message_id=seen_message_id,
        created_at=now,
        expires_at=func.now() + CONFIRM_TTL,
    )
    db.add(row)
    db.flush()
    return row
