"""The daily brief (#55): morning brief and evening wrap-up from the checklist.

One model call with the department role. The checklist is shown as lines
tagged ``[C1]``, ``[C2]``...; every line of the brief must cite at least
one of them, and code refuses anything else (rule 6). The service falls
back to a code-rendered brief when this fails, so the owner always gets
the list. The checklist itself is built by code, not by a model.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any

from jarvis_agents import prompts
from jarvis_agents.gateway import Effort, Gateway, Message, ModelRequest, Reservation
from jarvis_agents.output import (
    AgentOutputError,
    clean_list,
    clean_name,
    clean_text,
    load_object,
    quote,
)
from jarvis_agents.roles import Role

PROMPT = "daily_brief"
MAX_LINES = 8
MAX_LINE_CHARS = 240
MAX_REFS = 6


class Moment(StrEnum):
    """Which brief this is."""

    MORNING = "morning"
    EVENING = "evening"


_NAMES = {Moment.MORNING: "morning brief", Moment.EVENING: "evening wrap-up"}

BRIEF_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "refs": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["text", "refs"],
                "additionalProperties": False,
            },
        },
        "closing": {"type": "string"},
    },
    "required": ["lines", "closing"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class BriefLine:
    """One line of the brief, citing checklist items by their source refs."""

    text: str
    sources: tuple[str, ...]


@dataclass(frozen=True)
class Brief:
    """A checked brief."""

    lines: tuple[BriefLine, ...]
    closing: str
    request_id: uuid.UUID | None = None
    prompt_ref: str = ""


def _ref(index: int) -> str:
    return f"C{index + 1}"


def render_checklist(items: Sequence[str]) -> str:
    """The checklist lines as one data block, each tagged ``[C1]``..."""
    return quote(
        "checklist", "\n".join(f"[{_ref(i)}] {t}" for i, t in enumerate(items))
    )


def parse_brief(text: str, known: dict[str, str]) -> Brief:
    """Check the model's JSON. ``known`` maps ``C1``... to source refs."""
    data = load_object(text, BRIEF_SCHEMA["required"], "daily brief")
    lines = []
    for raw in clean_list(data["lines"], "lines", MAX_LINES):
        if not isinstance(raw, dict) or set(raw) != {"text", "refs"}:
            msg = "brief line has the wrong fields"
            raise AgentOutputError(msg)
        body = clean_text(raw["text"], "line", MAX_LINE_CHARS)
        refs = [
            clean_text(r, "ref", 8) for r in clean_list(raw["refs"], "refs", MAX_REFS)
        ]
        if not body or not refs:
            msg = "a brief line needs text and at least one ref"
            raise AgentOutputError(msg)
        if not set(refs) <= set(known):
            msg = "a brief line cites something not on the checklist"
            raise AgentOutputError(msg)
        lines.append(BriefLine(body, tuple(dict.fromkeys(known[r] for r in refs))))
    if not lines:
        msg = "the brief is empty"
        raise AgentOutputError(msg)
    closing = clean_text(data["closing"], "closing", MAX_LINE_CHARS)
    return Brief(lines=tuple(lines), closing=closing)


async def write_brief[R: Reservation](
    gateway: Gateway[R],
    *,
    owner_id: uuid.UUID,
    assistant_name: str,
    moment: Moment,
    today: date,
    items: Sequence[tuple[str, str]],
) -> Brief:
    """Write the brief. ``items`` are (source ref, rendered line) pairs."""
    if not items:
        msg = "nothing on the checklist"
        raise ValueError(msg)
    prompt = prompts.load(PROMPT)
    known = {_ref(i): source for i, (source, _) in enumerate(items)}
    content = "\n\n".join(
        [
            f"This is the {_NAMES[moment]}.",
            f"Today's date: {today.isoformat()}",
            render_checklist([line for _, line in items]),
        ]
    )
    response = await gateway.complete(
        ModelRequest(
            owner_id=owner_id,
            role=Role.DEPARTMENT,
            system=prompt.render(assistant_name=clean_name(assistant_name)),
            messages=[Message(role="user", content=content)],
            effort=Effort.LOW,
            response_schema=BRIEF_SCHEMA,
        )
    )
    if response.stop_reason != "end_turn":
        msg = f"daily brief stopped early ({response.stop_reason})"
        raise AgentOutputError(msg)
    brief = parse_brief(response.text, known)
    return Brief(
        lines=brief.lines,
        closing=brief.closing,
        request_id=response.request_id,
        prompt_ref=prompt.ref,
    )
