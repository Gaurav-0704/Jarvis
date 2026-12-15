"""The Personal CEO (#51): plans a task and reviews its department's result.

Two steps, each one model call with the CEO role:

* :func:`plan_task` decides whether a department is needed (activation on
  demand) and writes the brief, inside the task's fixed scope.
* :func:`review_result` is verification level L3: the CEO checks the
  department's result against the scope, the thread and its sources, and
  accepts it, asks for one revision, or rejects it.

Neither step has tools or writes anything; service code stores the outcome.
How many revisions are allowed is decided in code (service side), not here.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from jarvis_agents import prompts
from jarvis_agents import thread as threads
from jarvis_agents.departments import Ceo, Department, of
from jarvis_agents.gateway import Effort, Gateway, Message, ModelRequest, Reservation
from jarvis_agents.life_admin import MAX_FACTS, DepartmentResult
from jarvis_agents.output import (
    AgentOutputError,
    clean_name,
    clip,
    load_object,
    quote,
    text_field,
)
from jarvis_agents.roles import Role

PLAN_PROMPT = "personal_ceo_plan"
REVIEW_PROMPT = "personal_ceo_review"
MAX_BRIEF_CHARS = 1200
MAX_REPLY_CHARS = 1500
MAX_NOTES_CHARS = 1200
NO_DEPARTMENT = "none"


class PlanCost(StrEnum):
    """How the owner's task itself would be done (ADR 0043 D2): not what
    the assistant spends (code states that, never a model)."""

    FREE = "free"
    METERED = "metered"
    PAID = "paid"
    UNKNOWN = "unknown"


# Code-set, appended to the department's brief whenever the plan's cost
# isn't free (ADR 0043 D2), so thread text can't drop it.
FREE_FIRST = (
    "Find a zero-cost way first and list it as the first option; "
    "mark every option's cost."
)


PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "department": {
            "type": "string",
            "enum": [*(d.value for d in of(Ceo.PERSONAL)), NO_DEPARTMENT],
        },
        "brief": text_field(MAX_BRIEF_CHARS),
        "reply": text_field(MAX_REPLY_CHARS),
        "cost": {"type": "string", "enum": [c.value for c in PlanCost]},
    },
    "required": ["department", "brief", "reply", "cost"],
    "additionalProperties": False,
}


class Verdict(StrEnum):
    """The CEO's L3 decision on a department result."""

    ACCEPT = "accept"
    REVISE = "revise"
    REJECT = "reject"


REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": [v.value for v in Verdict]},
        "notes": text_field(MAX_NOTES_CHARS),
        "reply": text_field(MAX_REPLY_CHARS),
    },
    "required": ["verdict", "notes", "reply"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class CeoPlan:
    """A checked plan. ``department`` None means no department is needed.
    ``brief`` already ends with :data:`FREE_FIRST` when ``cost`` isn't free."""

    department: Department | None
    brief: str
    reply: str
    cost: PlanCost = PlanCost.UNKNOWN
    request_id: uuid.UUID | None = None
    prompt_ref: str = ""


@dataclass(frozen=True)
class CeoReview:
    """A checked L3 review."""

    verdict: Verdict
    notes: str
    reply: str
    request_id: uuid.UUID | None = None
    prompt_ref: str = ""


def parse_plan(text: str, ceo: Ceo = Ceo.PERSONAL) -> CeoPlan:
    """Check a CEO's plan JSON. Only ``ceo``'s own departments are
    accepted: a CEO can't activate another CEO's department (#134)."""
    data = load_object(text, PLAN_SCHEMA["required"], "ceo plan")
    raw = data["department"]
    if raw == NO_DEPARTMENT:
        department = None
    else:
        try:
            department = Department(raw)
        except ValueError:
            msg = "unknown department"
            raise AgentOutputError(msg) from None
        if department not in of(ceo):
            msg = "a department of another CEO"
            raise AgentOutputError(msg)
    brief = clip(data["brief"], "brief", MAX_BRIEF_CHARS)
    reply = clip(data["reply"], "reply", MAX_REPLY_CHARS)
    if not reply:
        msg = "plan reply is empty"
        raise AgentOutputError(msg)
    if department is not None and not brief:
        msg = "a department needs a brief"
        raise AgentOutputError(msg)
    try:
        cost = PlanCost(data["cost"])
    except (ValueError, TypeError):
        msg = "unknown plan cost"
        raise AgentOutputError(msg) from None
    if department is None:
        brief = ""
    elif cost is not PlanCost.FREE:
        brief = f"{brief}\n\n{FREE_FIRST}"
    return CeoPlan(department=department, brief=brief, reply=reply, cost=cost)


def parse_review(text: str) -> CeoReview:
    """Check the CEO's review JSON."""
    data = load_object(text, REVIEW_SCHEMA["required"], "ceo review")
    try:
        verdict = Verdict(data["verdict"])
    except ValueError:
        msg = "unknown verdict"
        raise AgentOutputError(msg) from None
    notes = clip(data["notes"], "notes", MAX_NOTES_CHARS)
    reply = clip(data["reply"], "reply", MAX_REPLY_CHARS)
    if verdict is Verdict.ACCEPT and not reply:
        msg = "an accepted review needs a reply"
        raise AgentOutputError(msg)
    if verdict is not Verdict.ACCEPT and not notes:
        msg = "a revise or reject verdict needs notes"
        raise AgentOutputError(msg)
    if verdict is not Verdict.ACCEPT:
        reply = ""
    return CeoReview(verdict=verdict, notes=notes, reply=reply)


async def ask_ceo[R: Reservation](
    gateway: Gateway[R],
    owner_id: uuid.UUID,
    prompt: prompts.Prompt,
    assistant_name: str,
    parts: Sequence[str],
    schema: dict[str, Any],
    budget: R | None = None,
) -> tuple[str, uuid.UUID]:
    """One CEO-role call (plan or review), shared by both CEOs. Returns the
    answer text and the gateway's request id."""
    response = await gateway.complete(
        ModelRequest(
            owner_id=owner_id,
            role=Role.CEO,
            system=prompt.render(assistant_name=clean_name(assistant_name)),
            messages=[Message(role="user", content="\n\n".join(parts))],
            effort=Effort.MEDIUM,
            response_schema=schema,
            budget=budget,
        )
    )
    if response.stop_reason != "end_turn":
        msg = f"ceo stopped early ({response.stop_reason})"
        raise AgentOutputError(msg)
    return response.text, response.request_id


async def plan_task[R: Reservation](
    gateway: Gateway[R],
    *,
    owner_id: uuid.UUID,
    assistant_name: str,
    scope: str,
    thread: Sequence[threads.ThreadMessage],
) -> CeoPlan:
    """Decide whether a department is needed, and brief it."""
    prompt = prompts.load(PLAN_PROMPT)
    text, request_id = await ask_ceo(
        gateway,
        owner_id,
        prompt,
        assistant_name,
        [quote("scope", scope), threads.render(thread)],
        PLAN_SCHEMA,
    )
    plan = parse_plan(text)
    return CeoPlan(
        department=plan.department,
        brief=plan.brief,
        reply=plan.reply,
        cost=plan.cost,
        request_id=request_id,
        prompt_ref=prompt.ref,
    )


async def review_result[R: Reservation](
    gateway: Gateway[R],
    *,
    owner_id: uuid.UUID,
    assistant_name: str,
    scope: str,
    brief: str,
    thread: Sequence[threads.ThreadMessage],
    result: DepartmentResult,
    facts: Sequence[tuple[str, str]] = (),
) -> CeoReview:
    """L3: check the department's result before the owner sees it.
    ``facts`` are the code-rendered lines the department was shown (Personal
    Finance); the reviewer sees the same ``[F#]`` block, and sources that
    cite them are shown by those refs."""
    prompt = prompts.load(REVIEW_PROMPT)
    shown = list(facts[:MAX_FACTS])
    refs = {
        **threads.refs_of(thread),
        **{source: f"F{i + 1}" for i, (source, _) in enumerate(shown)},
    }
    blocks = [quote("scope", scope), quote("brief", brief), threads.render(thread)]
    if shown:
        lines = [f"[F{i + 1}] {t}" for i, (_, t) in enumerate(shown)]
        blocks.append(quote("facts", "\n".join(lines)))
    blocks.append(quote("department_result", result.as_data(refs)))
    text, request_id = await ask_ceo(
        gateway,
        owner_id,
        prompt,
        assistant_name,
        blocks,
        REVIEW_SCHEMA,
    )
    review = parse_review(text)
    return CeoReview(
        verdict=review.verdict,
        notes=review.notes,
        reply=review.reply,
        request_id=request_id,
        prompt_ref=prompt.ref,
    )
