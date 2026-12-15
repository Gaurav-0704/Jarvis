"""The Business CEO (#133): plans a business task and reviews its result.

Same two steps as the Personal CEO (:mod:`jarvis_agents.personal_ceo`),
each one model call with the CEO role and its own pinned prompt:

* :func:`plan_task` answers the owner itself (a question back) or activates
  one of its own departments on demand (Strategy & Research in this slice)
  with a brief, inside the task's fixed scope. It can't name a Personal CEO
  department: its schema lists only its own, and code checks again.
* :func:`review_result` is L3: accept, ask for one revision, or reject. It
  reviews research, drafts (#138) and Board outcomes (#141) alike.

Neither step has tools or writes anything; service code stores the outcome.
The schemas are separate objects from the Personal CEO's (same shape for
the review) so test scripts and audit can tell the CEOs apart.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from jarvis_agents import prompts
from jarvis_agents import thread as threads
from jarvis_agents.departments import Ceo, of
from jarvis_agents.gateway import Gateway, Reservation
from jarvis_agents.output import quote, text_field
from jarvis_agents.personal_ceo import (
    MAX_BRIEF_CHARS,
    MAX_REPLY_CHARS,
    NO_DEPARTMENT,
    REVIEW_SCHEMA,
    CeoPlan,
    CeoReview,
    PlanCost,
    ask_ceo,
    parse_plan,
    parse_review,
)


class Reviewable(Protocol):
    """A result the CEO can review: research, drafts or a Board outcome."""

    def as_data(self, refs: Mapping[str, str] | None = None) -> str:
        """The result as JSON, with source ids shown as thread refs."""
        ...


PLAN_PROMPT = "business_ceo_plan"
REVIEW_PROMPT = "business_ceo_review"

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "department": {
            "type": "string",
            "enum": [*(d.value for d in of(Ceo.BUSINESS)), NO_DEPARTMENT],
        },
        "brief": text_field(MAX_BRIEF_CHARS),
        "reply": text_field(MAX_REPLY_CHARS),
        "cost": {"type": "string", "enum": [c.value for c in PlanCost]},
    },
    "required": ["department", "brief", "reply", "cost"],
    "additionalProperties": False,
}

BUSINESS_REVIEW_SCHEMA: dict[str, Any] = {
    **REVIEW_SCHEMA,
    "properties": dict(REVIEW_SCHEMA["properties"]),
}


async def plan_task[R: Reservation](
    gateway: Gateway[R],
    *,
    owner_id: uuid.UUID,
    assistant_name: str,
    scope: str,
    thread: Sequence[threads.ThreadMessage],
    pages: Sequence[tuple[str, str]] = (),
) -> CeoPlan:
    """Decide whether a department is needed, and brief it. ``pages`` are
    the task's read pages as (label, site), written by code (#620): the
    plan can then send Strategy & Research to them."""
    prompt = prompts.load(PLAN_PROMPT)
    parts = [quote("scope", scope), threads.render(thread)]
    if pages:
        lines = [f"[{label}] {site}, read in this task" for label, site in pages]
        parts.append(quote("read_pages", "\n".join(lines)))
    text, request_id = await ask_ceo(
        gateway, owner_id, prompt, assistant_name, parts, PLAN_SCHEMA
    )
    plan = parse_plan(text, Ceo.BUSINESS)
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
    result: Reviewable,
    budget: R | None = None,
) -> CeoReview:
    """L3: check the department's result before the owner sees it."""
    prompt = prompts.load(REVIEW_PROMPT)
    text, request_id = await ask_ceo(
        gateway,
        owner_id,
        prompt,
        assistant_name,
        [
            quote("scope", scope),
            quote("brief", brief),
            threads.render(thread),
            quote("department_result", result.as_data(threads.refs_of(thread))),
        ],
        BUSINESS_REVIEW_SCHEMA,
        budget,
    )
    review = parse_review(text)
    return CeoReview(
        verdict=review.verdict,
        notes=review.notes,
        reply=review.reply,
        request_id=request_id,
        prompt_ref=prompt.ref,
    )
