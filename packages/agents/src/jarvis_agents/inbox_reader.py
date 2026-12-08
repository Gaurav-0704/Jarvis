"""The quarantined inbox reader (#163, ADR 0014).

The only model that ever reads an email's text. It has **no tools**, sees one
email at a time with no memory and no access to the owner's records, and its
answer is **typed fields only**: a closed set of kinds, dates, a time, an
amount and a currency code. There is no free-text field, so a hostile email
has nothing to smuggle instructions through. Code checks every field and
refuses the whole answer on any doubt (:class:`AgentOutputError`).

What a planner or the daily brief sees later is a line rendered by code
from these fields and the sender's domain (also code-extracted), never the
email or the reader's words.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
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

PROMPT = "inbox_reader"
MAX_ITEMS = 3
MAX_OUTPUT_TOKENS = 512
KINDS = ("bill", "meeting", "order", "deadline")
CURRENCIES = ("USD", "EUR", "GBP", "CAD", "AUD", "INR", "JPY", "CHF")
# A date more than this far from the email's arrival is refused: a hostile
# email can't push an item years out or back.
PAST_DAYS = 60
FUTURE_DAYS = 400
MAX_AMOUNT = Decimal("10000000")
# ASCII digits only: \d also matches digits of other scripts (#445).
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
_AMOUNT = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,2})?")
ITEM_FIELDS = ("kind", "date", "time", "amount", "currency")

_NULLABLE_STRING = {"anyOf": [{"type": "string"}, {"type": "null"}]}
READER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "date": _NULLABLE_STRING,
                    "time": _NULLABLE_STRING,
                    "amount": _NULLABLE_STRING,
                    "currency": {
                        "anyOf": [
                            {"type": "string", "enum": list(CURRENCIES)},
                            {"type": "null"},
                        ]
                    },
                },
                "required": list(ITEM_FIELDS),
                "additionalProperties": False,
            },
        },
    },
    "required": ["items"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class InboxItem:
    """One checked item. No text from the email."""

    kind: str
    on_date: date | None
    at_time: str | None
    amount: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class ReaderResult:
    """A checked answer."""

    items: tuple[InboxItem, ...]
    request_id: uuid.UUID | None = None
    prompt_ref: str = ""


@dataclass(frozen=True)
class EmailForReader:
    """What the reader is shown, already prepared by code: links replaced by
    "link to <host> (not opened)", hidden text gone, a fixed note for flags.
    DLP runs on all of it in the gateway."""

    received: date
    sender_domain: str
    subject: str
    body: str
    note: str


def _nullable_str(value: object, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        msg = f"{field} must be a string or null"
        raise AgentOutputError(msg)
    return value.strip()


def _parse_item(raw: object, received: date) -> InboxItem:
    if not isinstance(raw, dict) or set(raw) != set(ITEM_FIELDS):
        msg = "reader item has the wrong fields"
        raise AgentOutputError(msg)
    kind = raw["kind"]
    if kind not in KINDS:
        msg = "reader item kind is outside the fixed set"
        raise AgentOutputError(msg)
    text_date = _nullable_str(raw["date"], "date")
    text_time = _nullable_str(raw["time"], "time")
    text_amount = _nullable_str(raw["amount"], "amount")
    currency = _nullable_str(raw["currency"], "currency")

    on_date: date | None = None
    if text_date is not None:
        if not _DATE.fullmatch(text_date):
            msg = "reader date is not YYYY-MM-DD"
            raise AgentOutputError(msg)
        try:
            on_date = date.fromisoformat(text_date)
        except ValueError:
            msg = "reader date is not a real date"
            raise AgentOutputError(msg) from None
        if not (
            received - timedelta(days=PAST_DAYS)
            <= on_date
            <= received + timedelta(days=FUTURE_DAYS)
        ):
            msg = "reader date is too far from when the email arrived"
            raise AgentOutputError(msg)
    if text_time is not None and (on_date is None or not _TIME.fullmatch(text_time)):
        msg = "reader time is not HH:MM on a date"
        raise AgentOutputError(msg)

    amount: Decimal | None = None
    if text_amount is not None:
        if not _AMOUNT.fullmatch(text_amount):
            msg = "reader amount is not a plain number"
            raise AgentOutputError(msg)
        try:
            amount = Decimal(text_amount)
        except InvalidOperation:
            msg = "reader amount is not a number"
            raise AgentOutputError(msg) from None
        if amount > MAX_AMOUNT:
            msg = "reader amount is out of range"
            raise AgentOutputError(msg)
    if currency is not None and currency not in CURRENCIES:
        msg = "reader currency is outside the fixed set"
        raise AgentOutputError(msg)
    if (amount is None) != (currency is None):
        msg = "reader amount and currency must come together"
        raise AgentOutputError(msg)
    if amount is not None and kind not in ("bill", "order"):
        msg = "only bills and orders have amounts"
        raise AgentOutputError(msg)
    if kind in ("bill", "meeting", "deadline") and on_date is None:
        msg = f"a {kind} needs a date"
        raise AgentOutputError(msg)
    if text_time is not None and kind != "meeting":
        msg = "only meetings have a time"
        raise AgentOutputError(msg)
    return InboxItem(kind, on_date, text_time, amount, currency)


def parse_answer(text: str, received: date) -> tuple[InboxItem, ...]:
    """Check the reader's JSON: exact fields, closed sets, bounded values,
    no duplicates. Anything off refuses the whole answer."""
    data = load_object(text, READER_SCHEMA["required"], "inbox reader")
    items = tuple(
        _parse_item(raw, received)
        for raw in clean_list(data["items"], "items", MAX_ITEMS)
    )
    if len(set(items)) != len(items):
        msg = "reader repeated an item"
        raise AgentOutputError(msg)
    return items


def render_email(email: EmailForReader) -> str:
    """The user message: facts from code, then the email as a data block."""
    header = "\n".join(
        [
            f"Arrived: {email.received.isoformat()}",
            f"Sender domain: {email.sender_domain}",
            *([email.note] if email.note else []),
        ]
    )
    return "\n\n".join(
        [header, quote("subject", email.subject), quote("email", email.body)]
    )


async def read_email[R: Reservation](
    gateway: Gateway[R],
    *,
    owner_id: uuid.UUID,
    assistant_name: str,
    email: EmailForReader,
) -> ReaderResult:
    """One reader call for one email. No tools; typed answer; checked."""
    prompt = prompts.load(PROMPT)
    response = await gateway.complete(
        ModelRequest(
            owner_id=owner_id,
            role=Role.DEPARTMENT,
            system=prompt.render(assistant_name=clean_name(assistant_name)),
            messages=[Message(role="user", content=render_email(email))],
            max_tokens=MAX_OUTPUT_TOKENS,
            effort=Effort.LOW,
            response_schema=READER_SCHEMA,
        )
    )
    if response.stop_reason != "end_turn":
        msg = f"inbox reader stopped early ({response.stop_reason})"
        raise AgentOutputError(msg)
    return ReaderResult(
        items=parse_answer(response.text, email.received),
        request_id=response.request_id,
        prompt_ref=prompt.ref,
    )
