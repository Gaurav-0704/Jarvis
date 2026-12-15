"""The Life Admin department (#51): turns a CEO brief into suggestions.

It has no tools and writes nothing. Its result is a list of suggested
items (reminders, commitments, checklist entries, notes), each citing the
owner messages it comes from, plus questions for the owner. Service code
shows them as suggestions; nothing is saved until the owner accepts it.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from enum import StrEnum
from typing import Any

from jarvis_agents import prompts
from jarvis_agents import thread as threads
from jarvis_agents.checked import complete_checked
from jarvis_agents.gateway import Effort, Gateway, Message, ModelRequest, Reservation
from jarvis_agents.output import (
    AgentOutputError,
    SuspectOutputError,
    check_shape,
    clean_name,
    clean_text,
    clip,
    list_field,
    load_object,
    quote,
    take,
    text_field,
)
from jarvis_agents.roles import Role

PROMPT = "life_admin"
MAX_SUMMARY_CHARS = 600
MAX_ITEM_CHARS = 300
MAX_ITEMS = 20
MAX_QUESTIONS = 5
MAX_SOURCES = 5
MAX_WHO_CHARS = 120
MAX_FACTS = 30


class ItemKind(StrEnum):
    """What a suggested item is."""

    REMINDER = "reminder"
    COMMITMENT = "commitment"
    CHECKLIST = "checklist"
    NOTE = "note"
    WANT = "want"  # something another person wants (#53)
    DATE = "date"  # an important date for another person (#53)


# Kinds about another person: they need ``who``.
PERSON_KINDS = frozenset({ItemKind.COMMITMENT, ItemKind.WANT, ItemKind.DATE})
# Kinds for the owner to do, stored as reminders (#74). ``who`` is optional:
# the person it's about ("call Niha"), so it links to their card.
OWNER_KINDS = frozenset({ItemKind.REMINDER, ItemKind.CHECKLIST})


class Direction(StrEnum):
    """Which way a commitment goes."""

    BY_ME = "by_me"  # the owner promised it
    TO_ME = "to_me"  # someone promised it to the owner


NO_DIRECTION = "none"
_ITEM_FIELDS = ("kind", "text", "due", "who", "direction", "sources")
_SOURCES = list_field({"type": "string"}, MAX_SOURCES)

# Sizes are stated in each field's description (the API can't enforce
# them); code keeps the first entries and cuts long text (#614).
RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": text_field(MAX_SUMMARY_CHARS),
        "items": list_field(
            {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": [k.value for k in ItemKind]},
                    "text": text_field(MAX_ITEM_CHARS),
                    "due": {"type": "string"},
                    "who": text_field(MAX_WHO_CHARS),
                    "direction": {
                        "type": "string",
                        "enum": [*(d.value for d in Direction), NO_DIRECTION],
                    },
                    "sources": _SOURCES,
                },
                "required": list(_ITEM_FIELDS),
                "additionalProperties": False,
            },
            MAX_ITEMS,
        ),
        "questions": list_field(text_field(MAX_ITEM_CHARS), MAX_QUESTIONS),
    },
    "required": ["summary", "items", "questions"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Item:
    """One suggestion. ``sources`` are owner message ids from the thread.

    ``who`` is the other person: required for commitments, wants and
    dates, optional for reminders and checklist entries, never on notes.
    ``direction`` is set for commitments only.
    """

    kind: ItemKind
    text: str
    due: date | None
    sources: tuple[str, ...]
    who: str = ""
    direction: Direction | None = None
    # A yearly date (month, day) with no year: only for kind ``date``.
    month_day: tuple[int, int] | None = None

    @property
    def due_text(self) -> str:
        """``YYYY-MM-DD``, ``MM-DD`` for a yearly date, or empty."""
        if self.due:
            return self.due.isoformat()
        if self.month_day:
            return f"{self.month_day[0]:02d}-{self.month_day[1]:02d}"
        return ""


@dataclass(frozen=True)
class DepartmentResult:
    """A checked Life Admin result."""

    summary: str
    items: tuple[Item, ...]
    questions: tuple[str, ...]
    request_id: uuid.UUID | None = None
    prompt_ref: str = ""

    def as_data(self, refs: Mapping[str, str] | None = None) -> str:
        """The result as JSON, for the CEO's review (code-serialised).
        ``refs`` maps source ids back to the refs the reviewer sees."""
        refs = refs or {}
        items = [
            {
                **asdict(i),
                "sources": [refs.get(s, s) for s in i.sources],
                "due": i.due_text,
                "direction": i.direction.value if i.direction else NO_DIRECTION,
            }
            for i in self.items
        ]
        return json.dumps(
            {"summary": self.summary, "items": items, "questions": self.questions},
            ensure_ascii=False,
            indent=1,
        )


def _item(raw: object, known: Mapping[str, str]) -> Item:
    if not isinstance(raw, dict) or set(raw) != set(_ITEM_FIELDS):
        msg = "item has the wrong fields"
        raise SuspectOutputError(msg)
    try:
        kind = ItemKind(raw["kind"])
    except ValueError:
        msg = "unknown item kind"
        raise AgentOutputError(msg) from None
    text = clip(raw["text"], "item text", MAX_ITEM_CHARS)
    if not text:
        msg = "item text is empty"
        raise AgentOutputError(msg)
    due, month_day = _due(clean_text(raw["due"], "due", 10), kind)
    sources = tuple(
        clean_text(s, "source", 80)
        for s in take(raw["sources"], "sources", MAX_SOURCES)
    )
    if not sources:
        msg = "item cites no source"
        raise AgentOutputError(msg)
    if not set(sources) <= set(known):
        msg = "item cites a message that isn't the owner's in this thread"
        raise AgentOutputError(msg)
    sources = tuple(dict.fromkeys(known[s] for s in sources))
    who = " ".join(clip(raw["who"], "who", MAX_WHO_CHARS).split())
    if raw["direction"] == NO_DIRECTION:
        direction = None
    else:
        try:
            direction = Direction(raw["direction"])
        except ValueError:
            msg = "unknown direction"
            raise AgentOutputError(msg) from None
    if kind is ItemKind.COMMITMENT and not (who and direction):
        msg = "a commitment needs who and direction"
        raise AgentOutputError(msg)
    if kind is not ItemKind.COMMITMENT and direction is not None:
        msg = "only a commitment has a direction"
        raise AgentOutputError(msg)
    if kind in PERSON_KINDS and not who:
        msg = "a commitment, want or date needs who"
        raise AgentOutputError(msg)
    if who and kind not in PERSON_KINDS | OWNER_KINDS:
        msg = "a note has no who"
        raise AgentOutputError(msg)
    if kind is ItemKind.DATE and not (due or month_day):
        msg = "a date item needs its date"
        raise AgentOutputError(msg)
    if kind is ItemKind.WANT and due:
        msg = "a want has no due date"
        raise AgentOutputError(msg)
    return Item(
        kind=kind,
        text=text,
        due=due,
        sources=sources,
        who=who,
        direction=direction,
        month_day=month_day,
    )


_MONTH_DAY = re.compile(r"(\d{2})-(\d{2})")


def _due(text: str, kind: ItemKind) -> tuple[date | None, tuple[int, int] | None]:
    """A full date, or (for a ``date`` item only) a yearly MM-DD."""
    if not text:
        return None, None
    if kind is ItemKind.DATE and (m := _MONTH_DAY.fullmatch(text)):
        month, day = int(m.group(1)), int(m.group(2))
        try:
            date(2000, month, day)  # a leap year, so 02-29 is allowed
        except ValueError:
            msg = "due is not a real MM-DD date"
            raise AgentOutputError(msg) from None
        return None, (month, day)
    try:
        return date.fromisoformat(text), None
    except ValueError:
        msg = "due is not a YYYY-MM-DD date"
        raise AgentOutputError(msg) from None


def parse_result(text: str, known_sources: Mapping[str, str]) -> DepartmentResult:
    """Check the department's JSON answer.

    ``known_sources`` maps the refs of the owner messages the department
    was shown to their source ids. Items are returned citing source ids;
    an item citing anything else is refused (rule 6).
    """
    data = load_object(text, RESULT_SCHEMA["required"], "life admin")
    check_shape(data, RESULT_SCHEMA)
    summary = clip(data["summary"], "summary", MAX_SUMMARY_CHARS)
    items = tuple(
        _item(i, known_sources) for i in take(data["items"], "items", MAX_ITEMS)
    )
    questions = tuple(
        q
        for q in (
            clip(x, "question", MAX_ITEM_CHARS)
            for x in take(data["questions"], "questions", MAX_QUESTIONS)
        )
        if q
    )
    if not (summary and (items or questions)):
        msg = "result has no summary, items or questions"
        raise AgentOutputError(msg)
    return DepartmentResult(summary=summary, items=items, questions=questions)


async def run[R: Reservation](
    gateway: Gateway[R],
    *,
    owner_id: uuid.UUID,
    assistant_name: str,
    scope: str,
    brief: str,
    thread: Sequence[threads.ThreadMessage],
    today: date,
    time_zone: str = "UTC",
    notes: str = "",
    prompt_name: str = PROMPT,
    facts: Sequence[tuple[str, str]] = (),
    allowed_kinds: frozenset[ItemKind] | None = None,
    who_allowed: bool = True,
) -> DepartmentResult:
    """Do one brief. ``today`` is the date in the owner's ``time_zone``;
    ``notes`` are the CEO's revision notes, if any.

    The Personal CEO's other departments (Personal Finance, Career; Phase 3
    slice 5) run through here with their own pinned ``prompt_name``.
    ``facts`` are (source id, line) pairs rendered by **code** from typed
    records (the inbox reader's bill and order items: enums, dates,
    amounts, a short sender domain; never email text, ADR 0014). They are
    tagged ``[F1]``... and items may cite them. ``allowed_kinds`` limits the
    item kinds a department may suggest; anything else refuses the answer.
    """
    prompt = prompts.load(prompt_name)
    parts = [
        f"Today's date: {today.isoformat()} "
        f"(time zone {clean_text(time_zone, 'time_zone', 64)})",
        quote("scope", scope),
        quote("brief", brief),
    ]
    if notes:
        parts.append(quote("revision_notes", notes))
    parts.append(threads.render(thread))
    shown = list(facts[:MAX_FACTS])
    fact_refs = {f"F{i + 1}": source for i, (source, _) in enumerate(shown)}
    if shown:
        lines = [f"[F{i + 1}] {line}" for i, (_, line) in enumerate(shown)]
        parts.append(quote("facts", "\n".join(lines)))
    known = {**threads.owner_refs(thread), **fact_refs}

    def check(text: str) -> DepartmentResult:
        result = parse_result(text, known)
        if allowed_kinds is not None and any(
            i.kind not in allowed_kinds for i in result.items
        ):
            msg = "an item kind this department may not suggest"
            raise AgentOutputError(msg)
        if not who_allowed and any(i.who for i in result.items):
            # No person cards from inbox data (slice 5 review, S5-4).
            msg = "this department may not name a person"
            raise AgentOutputError(msg)
        return result

    result, response = await complete_checked(
        gateway,
        ModelRequest(
            owner_id=owner_id,
            role=Role.DEPARTMENT,
            system=prompt.render(assistant_name=clean_name(assistant_name)),
            messages=[Message(role="user", content="\n\n".join(parts))],
            effort=Effort.MEDIUM,
            response_schema=RESULT_SCHEMA,
        ),
        check,
        "life admin",
    )
    return DepartmentResult(
        summary=result.summary,
        items=result.items,
        questions=result.questions,
        request_id=response.request_id,
        prompt_ref=prompt.ref,
    )
