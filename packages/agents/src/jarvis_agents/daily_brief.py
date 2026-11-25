"""The daily brief (#55): morning brief and evening wrap-up from the checklist.

One model call with the department role. The checklist is shown as lines
tagged ``[C1]``, ``[C2]``... The model's answer is **constrained output**
(#60): it picks checklist lines by ref, in the order to show them, and gives
each a label from a fixed set. It writes no text at all. Code renders every
line from the record it cites, so the brief can't reword, invent or carry
injected text: the only thing the model decides is which records to show,
in what order, and how urgent each is. The service falls back to a
code-rendered brief when the answer is refused. The checklist itself is
built by code, not by a model.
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

# The fixed labels the model may choose: urgency only, never a fact (dates
# and who are in the code-rendered line itself).
LABELS: dict[str, str] = {
    "first": "Do first",
    "next": "Next",
    "later": "When you can",
    "tomorrow": "For tomorrow",
    "remember": "Remember",
}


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
                    "ref": {"type": "string"},
                    "label": {"type": "string", "enum": list(LABELS)},
                },
                "required": ["ref", "label"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["lines"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class BriefLine:
    """One line of the brief: the checklist item it shows (its source ref)
    and the label the model chose. The text comes from the item."""

    source: str
    label: str

    def render(self, item_text: str) -> str:
        """The line as shown: the fixed label, then the item's own text."""
        return f"{LABELS[self.label]}: {item_text}"


@dataclass(frozen=True)
class Brief:
    """A checked brief."""

    lines: tuple[BriefLine, ...]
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
    """Check the model's JSON. ``known`` maps ``C1``... to source refs. Each
    line is exactly a known ref and a fixed label; each item appears once."""
    data = load_object(text, BRIEF_SCHEMA["required"], "daily brief")
    lines: list[BriefLine] = []
    for raw in clean_list(data["lines"], "lines", MAX_LINES):
        if not isinstance(raw, dict) or set(raw) != {"ref", "label"}:
            msg = "brief line has the wrong fields"
            raise AgentOutputError(msg)
        ref = clean_text(raw["ref"], "ref", 8)
        label = clean_text(raw["label"], "label", 16)
        if ref not in known:
            msg = "a brief line cites something not on the checklist"
            raise AgentOutputError(msg)
        if label not in LABELS:
            msg = "a brief line has a label outside the fixed set"
            raise AgentOutputError(msg)
        if any(line.source == known[ref] for line in lines):
            msg = "a brief line repeats a checklist item"
            raise AgentOutputError(msg)
        lines.append(BriefLine(known[ref], label))
    if not lines:
        msg = "the brief is empty"
        raise AgentOutputError(msg)
    return Brief(lines=tuple(lines))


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
        request_id=response.request_id,
        prompt_ref=prompt.ref,
    )
