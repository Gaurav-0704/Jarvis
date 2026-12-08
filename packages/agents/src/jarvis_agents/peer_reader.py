"""The quarantined peer-message reader (Phase 10 slice 4b, ADR 0014).

The only model that ever reads a message another assistant sent. It has
**no tools**, sees one message at a time with no memory and no access to
the owner's records, and its answer is **closed typed fields only**: a kind
and a topic from fixed lists, a needs-reply flag and at most three dates
(with an optional time). There is no free-text field, so a hostile message
has nothing to carry instructions forward through (ADR 0014 decision 2).
Code checks every field and refuses the whole answer on any doubt
(:class:`AgentOutputError`).

What an agent or the app sees later is rendered by code from these fields
and the message's ``peer_message:`` ref, never the message or the
reader's words.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from jarvis_agents import prompts
from jarvis_agents.gateway import Effort, Gateway, Message, ModelRequest, Reservation
from jarvis_agents.output import (
    AgentOutputError,
    clean_list,
    clean_name,
    load_object,
    quote,
)
from jarvis_agents.roles import Role

PROMPT = "peer_reader"
MAX_TIMES = 3
MAX_OUTPUT_TOKENS = 256
KINDS = ("question", "request", "meeting", "update", "thanks", "other")
TOPICS = (
    "scheduling",
    "plans",
    "work",
    "family",
    "home",
    "shopping",
    "travel",
    "health",
    "other",
)
LEVELS = ("friend", "partner")
# A date further than this from when the message was sent is refused: a
# hostile message can't push a date years out or back.
PAST_DAYS = 60
FUTURE_DAYS = 400
# ASCII digits only: \d would also accept digits of other scripts.
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
FIELDS = ("kind", "topic", "needs_reply", "times")
TIME_FIELDS = ("date", "time")

READER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": list(KINDS)},
        "topic": {"type": "string", "enum": list(TOPICS)},
        "needs_reply": {"type": "boolean"},
        "times": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "date": {"type": "string"},
                    "time": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                },
                "required": list(TIME_FIELDS),
                "additionalProperties": False,
            },
        },
    },
    "required": list(FIELDS),
    "additionalProperties": False,
}


@dataclass(frozen=True)
class MessageTime:
    """A date the message mentions, with its time if stated (24-hour)."""

    on_date: date
    at_time: str | None


@dataclass(frozen=True)
class PeerReading:
    """A checked answer: closed fields, no text from the message."""

    kind: str
    topic: str
    needs_reply: bool
    times: tuple[MessageTime, ...]
    request_id: uuid.UUID | None = None
    prompt_ref: str = ""


@dataclass(frozen=True)
class MessageForReader:
    """What the reader is shown, prepared by code. The peer's display name
    is not included: it is the peer's own choice, so untrusted, and the
    reader doesn't need it. DLP runs on all of it in the gateway."""

    sent: date
    level: str
    text: str


def _parse_time(raw: object, sent: date) -> MessageTime:
    if not isinstance(raw, dict) or set(raw) != set(TIME_FIELDS):
        msg = "reader time has the wrong fields"
        raise AgentOutputError(msg)
    text_date, text_time = raw["date"], raw["time"]
    if not isinstance(text_date, str) or not _DATE.fullmatch(text_date):
        msg = "reader date is not YYYY-MM-DD"
        raise AgentOutputError(msg)
    try:
        on_date = date.fromisoformat(text_date)
    except ValueError:
        msg = "reader date is not a real date"
        raise AgentOutputError(msg) from None
    if not (
        sent - timedelta(days=PAST_DAYS)
        <= on_date
        <= sent + timedelta(days=FUTURE_DAYS)
    ):
        msg = "reader date is too far from when the message was sent"
        raise AgentOutputError(msg)
    if text_time is not None and (
        not isinstance(text_time, str) or not _TIME.fullmatch(text_time)
    ):
        msg = "reader time is not HH:MM"
        raise AgentOutputError(msg)
    return MessageTime(on_date, text_time)


def parse_answer(text: str, sent: date) -> PeerReading:
    """Check the reader's JSON: exact fields, closed sets, bounded dates, no
    duplicates. Anything off refuses the whole answer."""
    data = load_object(text, FIELDS, "peer reader")
    kind, topic, needs_reply = data["kind"], data["topic"], data["needs_reply"]
    if kind not in KINDS:
        msg = "reader kind is outside the fixed set"
        raise AgentOutputError(msg)
    if topic not in TOPICS:
        msg = "reader topic is outside the fixed set"
        raise AgentOutputError(msg)
    if not isinstance(needs_reply, bool):
        msg = "needs_reply must be true or false"
        raise AgentOutputError(msg)
    times = tuple(
        _parse_time(raw, sent) for raw in clean_list(data["times"], "times", MAX_TIMES)
    )
    if len(set(times)) != len(times):
        msg = "reader repeated a time"
        raise AgentOutputError(msg)
    if kind == "meeting" and not times:
        msg = "a meeting needs a date"
        raise AgentOutputError(msg)
    return PeerReading(kind, topic, needs_reply, times)


def render_message(message: MessageForReader) -> str:
    """The user message: facts from code, then the peer's text as data."""
    header = "\n".join(
        [
            f"Sent: {message.sent.isoformat()}",
            f"From: a paired assistant ({message.level} level)",
        ]
    )
    return "\n\n".join([header, quote("message", message.text)])


async def read_message[R: Reservation](
    gateway: Gateway[R],
    *,
    owner_id: uuid.UUID,
    assistant_name: str,
    message: MessageForReader,
) -> PeerReading:
    """One reader call for one message. No tools; typed answer; checked."""
    if message.level not in LEVELS:
        msg = "unknown peer level"
        raise ValueError(msg)
    prompt = prompts.load(PROMPT)
    response = await gateway.complete(
        ModelRequest(
            owner_id=owner_id,
            role=Role.DEPARTMENT,
            system=prompt.render(assistant_name=clean_name(assistant_name)),
            messages=[Message(role="user", content=render_message(message))],
            max_tokens=MAX_OUTPUT_TOKENS,
            effort=Effort.LOW,
            response_schema=READER_SCHEMA,
        )
    )
    if response.stop_reason != "end_turn":
        msg = f"peer reader stopped early ({response.stop_reason})"
        raise AgentOutputError(msg)
    reading = parse_answer(response.text, message.sent)
    return PeerReading(
        reading.kind,
        reading.topic,
        reading.needs_reply,
        reading.times,
        request_id=response.request_id,
        prompt_ref=prompt.ref,
    )
