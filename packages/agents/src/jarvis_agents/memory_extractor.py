"""The memory extractor (Phase 13.2, #662; docs/phases/phase-13.md, "How
extraction works").

One model call with the ``memory`` role reads a batch of the owner's new
chat messages and answers with **typed ops only**: add a memory, supersede
one it was shown, or flag a conflict. It has no tools and writes nothing
itself: code checks every op (:func:`parse_answer` here, then the core's
checks and the memory write gate) and applies what passes.

What it is shown, each line under a ref:

- ``S1``, ``S2``...: the owner's own new messages, with their dates. Only
  these can be a memory's source.
- ``C1``, ``C2``...: the assistant's turns between them, as context only, so
  "go with option 2" can be resolved. Code refuses a ``C`` ref as a source.
- ``M1``, ``M2``...: existing memories like the new messages, so a change of
  mind can supersede the right one.

Everything shown is data inside quoted blocks; the prompt says so, and the
limits are in code, not in the prompt.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from jarvis_agents import prompts
from jarvis_agents.gateway import Effort, Gateway, Message, ModelRequest, Reservation
from jarvis_agents.output import (
    AgentOutputError,
    check_shape,
    clean_name,
    clean_text,
    load_object,
    quote,
    take,
    text_field,
)
from jarvis_agents.roles import Role

PROMPT = "memory_extractor"
# The closed lists, the same as the database's (a core test checks they
# match jarvis_core.db.models).
KINDS = (
    "fact",
    "preference",
    "goal",
    "idea",
    "decision",
    "thinking",
    "routine",
    "skill",
    "constraint",
    "profile_note",
)
SENSITIVITY = ("normal", "personal", "sensitive")
TOPICS = ("general", "work", "health", "relationships", "finances")
OPS = ("add", "supersede", "conflict")
MAX_OPS = 20
MAX_TEXT = 300
MAX_WHY = 500
MAX_SOURCES = 10
# How much of each shown line goes into the request.
OWNER_CHARS = 2000
CONTEXT_CHARS = 600
MEMORY_CHARS = 300
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_REF = re.compile(r"[SCM][1-9][0-9]{0,2}")

_NULLABLE_STRING = {"anyOf": [{"type": "string"}, {"type": "null"}]}
OP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "op": {"type": "string", "enum": list(OPS)},
        "kind": {"type": "string", "enum": list(KINDS)},
        "text": text_field(MAX_TEXT, "One self-contained statement."),
        "why": {
            "anyOf": [
                text_field(MAX_WHY, "The reason, if the owner gave one."),
                {"type": "null"},
            ]
        },
        "valid_from": _NULLABLE_STRING,
        "valid_to": _NULLABLE_STRING,
        "importance": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
        "sensitivity": {"type": "string", "enum": list(SENSITIVITY)},
        "topic": {"type": "string", "enum": list(TOPICS)},
        "sources": {"type": "array", "items": {"type": "string"}},
        "replaces": _NULLABLE_STRING,
    },
    "required": [
        "op",
        "kind",
        "text",
        "why",
        "valid_from",
        "valid_to",
        "importance",
        "sensitivity",
        "topic",
        "sources",
        "replaces",
    ],
    "additionalProperties": False,
}
ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"ops": {"type": "array", "items": OP_SCHEMA}},
    "required": ["ops"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class OwnerLine:
    """One of the owner's new messages: ``S`` ref, its date in the owner's
    time zone, and its text."""

    ref: str
    day: date
    text: str


@dataclass(frozen=True)
class ContextLine:
    """One assistant turn, shown for context only (``C`` ref)."""

    ref: str
    text: str


@dataclass(frozen=True)
class KnownMemory:
    """An existing memory shown so it can be superseded (``M`` ref)."""

    ref: str
    kind: str
    text: str
    since: date | None
    status: str


@dataclass(frozen=True)
class Batch:
    """What the extractor reads. ``turns`` keeps the conversation's order:
    owner lines and context lines interleaved."""

    today: date
    zone: str
    turns: Sequence[OwnerLine | ContextLine]
    known: Sequence[KnownMemory] = ()
    topics_off: Sequence[str] = ()

    @property
    def owner_refs(self) -> dict[str, OwnerLine]:
        """The ``S`` refs shown, by ref."""
        return {t.ref: t for t in self.turns if isinstance(t, OwnerLine)}

    @property
    def memory_refs(self) -> frozenset[str]:
        """The ``M`` refs shown."""
        return frozenset(m.ref for m in self.known)


@dataclass(frozen=True)
class Op:
    """One checked op. ``sources`` are ``S`` refs shown; ``replaces`` an
    ``M`` ref shown (``supersede`` only)."""

    op: str
    kind: str
    text: str
    why: str | None
    valid_from: date | None
    valid_to: date | None
    importance: int
    sensitivity: str
    topic: str
    sources: tuple[str, ...]
    replaces: str | None


@dataclass(frozen=True)
class Extraction:
    """The checked ops, the dropped ones (reason codes only), and where
    they came from."""

    ops: tuple[Op, ...]
    dropped: tuple[str, ...] = ()
    request_id: uuid.UUID | None = None
    prompt_ref: str | None = None


class DroppedOpError(AgentOutputError):
    """One op is unusable; the rest of the answer still counts. ``code``
    says why (no model text)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _one_line(text: str, limit: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def render_batch(batch: Batch) -> str:
    """The user message: facts from code, then the quoted data blocks."""
    header = [
        f"Today's date: {batch.today.isoformat()}",
        f"The owner's time zone: {batch.zone}",
        "Topics the owner switched off (never extract these): "
        + (", ".join(sorted(batch.topics_off)) or "none"),
    ]
    memories = "\n".join(
        f"{m.ref} [{m.kind}, {m.status}"
        + (f", since {m.since.isoformat()}" if m.since else "")
        + f"] {_one_line(m.text, MEMORY_CHARS)}"
        for m in batch.known
    )
    lines = []
    for t in batch.turns:
        if isinstance(t, OwnerLine):
            said = _one_line(t.text, OWNER_CHARS)
            lines.append(f"{t.ref} ({t.day.isoformat()}) owner: {said}")
        else:
            lines.append(
                f"{t.ref} assistant (context only): {_one_line(t.text, CONTEXT_CHARS)}"
            )
    return "\n\n".join(
        [
            "\n".join(header),
            quote("memories", memories or "(none)"),
            quote("conversation", "\n".join(lines)),
        ]
    )


def _day(value: object, field: str) -> date | None:
    if value is None:
        return None
    text = clean_text(value, field, 10)
    if not _DATE.fullmatch(text):
        raise DroppedOpError(f"{field}_format")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise DroppedOpError(f"{field}_format") from None


def _parse_op(raw: dict[str, Any], batch: Batch) -> Op:
    op = raw["op"]
    if op not in OPS:
        raise DroppedOpError("op")
    if raw["kind"] not in KINDS:
        raise DroppedOpError("kind")
    if raw["sensitivity"] not in SENSITIVITY:
        raise DroppedOpError("sensitivity")
    if raw["topic"] not in TOPICS:
        raise DroppedOpError("topic")
    importance = raw["importance"]
    if type(importance) is not int or not 1 <= importance <= 5:
        raise DroppedOpError("importance")
    text = clean_text(raw["text"], "text", MAX_TEXT)
    if not text:
        raise DroppedOpError("text_empty")
    why = None if raw["why"] is None else clean_text(raw["why"], "why", MAX_WHY) or None
    shown = batch.owner_refs
    sources: list[str] = []
    for ref in raw["sources"]:
        name = clean_text(ref, "source", 8)
        if name.startswith("C"):
            raise DroppedOpError("context_source")  # the assistant's words
        if name not in shown:
            raise DroppedOpError("unknown_source")
        if name not in sources:
            sources.append(name)
    if not sources:
        raise DroppedOpError("no_source")
    if len(sources) > MAX_SOURCES:
        raise DroppedOpError("too_many_sources")
    replaces = None
    if raw["replaces"] is not None:
        replaces = clean_text(raw["replaces"], "replaces", 8)
        if replaces not in batch.memory_refs:
            raise DroppedOpError("unknown_replaces")
    if op == "supersede" and replaces is None:
        raise DroppedOpError("supersede_without_replaces")
    if op == "add" and replaces is not None:
        raise DroppedOpError("add_with_replaces")
    valid_from = _day(raw["valid_from"], "valid_from")
    valid_to = _day(raw["valid_to"], "valid_to")
    if valid_from and valid_to and valid_to < valid_from:
        raise DroppedOpError("valid_range")
    return Op(
        op=op,
        kind=raw["kind"],
        text=text,
        why=why,
        valid_from=valid_from,
        valid_to=valid_to,
        importance=importance,
        sensitivity=raw["sensitivity"],
        topic=raw["topic"],
        sources=tuple(sources),
        replaces=replaces,
    )


def parse_answer(text: str, batch: Batch) -> tuple[tuple[Op, ...], tuple[str, ...]]:
    """Check the extractor's JSON. A field outside the schema, a wrong type
    or a control character anywhere refuses the whole answer (it can only be
    tampered output). An op that is well formed but unusable (a ref it
    wasn't shown, a context turn as its source, a bad date) is dropped by
    itself, with a reason code. Returns (ops, dropped codes)."""
    data = load_object(text, ANSWER_SCHEMA["required"], "memory extractor")
    check_shape(data, ANSWER_SCHEMA)
    ops: list[Op] = []
    dropped: list[str] = []
    for raw in take(data["ops"], "ops", MAX_OPS):
        try:
            op = _parse_op(raw, batch)
        except DroppedOpError as exc:
            dropped.append(exc.code)
            continue
        if any(o.text == op.text and o.op == op.op for o in ops):
            dropped.append("repeat")
            continue
        ops.append(op)
    return tuple(ops), tuple(dropped)


def request_text(batch: Batch) -> str:
    """The text whose size sets the call's worst-case hold."""
    return prompts.load(PROMPT).text + render_batch(batch)


async def extract[R: Reservation](
    gateway: Gateway[R],
    *,
    owner_id: uuid.UUID,
    assistant_name: str,
    batch: Batch,
) -> Extraction:
    """One extractor call for one batch. No tools; typed ops; checked."""
    if not batch.owner_refs:
        msg = "nothing to extract"
        raise ValueError(msg)
    prompt = prompts.load(PROMPT)
    response = await gateway.complete(
        ModelRequest(
            owner_id=owner_id,
            role=Role.MEMORY,
            system=prompt.render(assistant_name=clean_name(assistant_name)),
            messages=[Message(role="user", content=render_batch(batch))],
            effort=Effort.LOW,
            response_schema=ANSWER_SCHEMA,
        )
    )
    if response.stop_reason != "end_turn":
        msg = f"memory extractor stopped early ({response.stop_reason})"
        raise AgentOutputError(msg)
    ops, dropped = parse_answer(response.text, batch)
    return Extraction(
        ops=ops,
        dropped=dropped,
        request_id=response.request_id,
        prompt_ref=prompt.ref,
    )
