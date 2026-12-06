"""The quarantined web reader (Phase 5 slice 3b, #149, ADR 0014, ADR 0029).

The only model that ever reads a fetched page's text. It has **no tools**,
sees one page at a time with no memory and none of the owner's records
(only the research scope the owner wrote), and its answer is a short list of
**claims, each with an exact quote from the page**. Code checks every claim
and refuses the whole answer on any doubt (:class:`AgentOutputError`):

* a quote must appear **verbatim** in the page text the reader was shown
  (whitespace aside), so a claim is tied to what the page really says;
* a claim or quote is one plain line, bounded, with no link or web address
  (links in pages are data, never followed: #68);
* no extra fields, no duplicates, at most :data:`MAX_CLAIMS`.

The Strategy & Research department, the Business CEO and the Board see the
checked claims only, each cited as ``web:<page id>.<n>`` and marked as said
by the page's site; the verifier reads the quote in its untrusted block.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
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

PROMPT = "web_reader"
MAX_CLAIMS = 6
MAX_CLAIM_CHARS = 300
MAX_QUOTE_CHARS = 300
MIN_QUOTE_CHARS = 12
MAX_OUTPUT_TOKENS = 1024
CLAIM_FIELDS = ("text", "quote")
# A web address in a claim could be turned into a fetch later: refused.
# Any scheme, "www.", a domain with a path, a bare domain with a common
# top-level domain, or an IP address (review of #296).
_TLDS = (
    "com|net|org|io|co|ai|app|dev|info|biz|xyz|me|us|uk|eu|de|fr|in|ru|cn|jp"
    "|ca|au|nl|ch|se|no|es|it|br|tv|cc|ly|gg|sh|site|online|shop|store"
    "|example|test|invalid|local|onion"
)
_ADDRESS = re.compile(
    r"[a-z][a-z0-9+.-]*://|\bwww\.|\b[a-z0-9-]+(?:\.[a-z0-9-]+)+/[^\s]"
    rf"|\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:{_TLDS})\b"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}\b",
    re.IGNORECASE,
)

READER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "quote": {"type": "string"},
                },
                "required": list(CLAIM_FIELDS),
                "additionalProperties": False,
            },
        },
    },
    "required": ["claims"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class WebClaim:
    """One checked claim: the reader's one-line statement and the exact
    words on the page that support it."""

    text: str
    quote: str


@dataclass(frozen=True)
class WebReading:
    """A checked answer for one page."""

    claims: tuple[WebClaim, ...]
    request_id: uuid.UUID | None = None
    prompt_ref: str = ""


@dataclass(frozen=True)
class PageForReader:
    """What the reader is shown, prepared by code: the site's host, the
    owner's research scope, a fixed note for converter flags, and the page's
    visible text (links already shown as data, DLP already applied)."""

    host: str
    scope: str
    note: str
    text: str


def flat(text: str) -> str:
    """Whitespace collapsed to single spaces: how quotes are compared."""
    return " ".join(text.split())


def _line(raw: object, field: str, limit: int) -> str:
    value = clean_text(raw, field, limit)
    if any(unicodedata.category(c) in ("Cf", "Co", "Cs") for c in value):
        # Bidi controls, zero-width and other invisible format characters
        # could hide or reorder text for the next reader (review of #296).
        msg = f"{field} has hidden characters"
        raise AgentOutputError(msg)
    if "\n" in value or "\t" in value:
        msg = f"{field} must be one line"
        raise AgentOutputError(msg)
    if _ADDRESS.search(value):
        msg = f"{field} has a web address"
        raise AgentOutputError(msg)
    return value


def _claim(raw: object, page: str) -> WebClaim:
    if not isinstance(raw, dict) or set(raw) != set(CLAIM_FIELDS):
        msg = "a claim must have exactly text and quote"
        raise AgentOutputError(msg)
    text = _line(raw["text"], "claim", MAX_CLAIM_CHARS)
    words = _line(raw["quote"], "quote", MAX_QUOTE_CHARS)
    if not text:
        msg = "a claim is empty"
        raise AgentOutputError(msg)
    if len(words) < MIN_QUOTE_CHARS:
        msg = "a quote is too short to check"
        raise AgentOutputError(msg)
    if flat(words) not in page:
        msg = "a quote is not on the page"
        raise AgentOutputError(msg)
    return WebClaim(text=text, quote=flat(words))


def parse_answer(text: str, page_text: str) -> tuple[WebClaim, ...]:
    """Check the reader's JSON against the page it was shown. Anything off
    refuses the whole answer."""
    data = load_object(text, READER_SCHEMA["required"], "web reader")
    page = flat(page_text)
    claims = tuple(
        _claim(raw, page) for raw in clean_list(data["claims"], "claims", MAX_CLAIMS)
    )
    if len({c.text for c in claims}) != len(claims) or len(
        {c.quote for c in claims}
    ) != len(claims):
        msg = "reader repeated a claim"
        raise AgentOutputError(msg)
    return claims


def render_page(page: PageForReader) -> str:
    """The user message: facts from code, then the page as a data block."""
    header = "\n".join([f"Site: {page.host}", *([page.note] if page.note else [])])
    return "\n\n".join(
        [header, quote("research_scope", page.scope), quote("page", page.text)]
    )


async def read_page[R: Reservation](
    gateway: Gateway[R],
    *,
    owner_id: uuid.UUID,
    assistant_name: str,
    page: PageForReader,
) -> WebReading:
    """One reader call for one page. No tools; typed answer; checked."""
    prompt = prompts.load(PROMPT)
    response = await gateway.complete(
        ModelRequest(
            owner_id=owner_id,
            role=Role.DEPARTMENT,
            system=prompt.render(assistant_name=clean_name(assistant_name)),
            messages=[Message(role="user", content=render_page(page))],
            max_tokens=MAX_OUTPUT_TOKENS,
            effort=Effort.LOW,
            response_schema=READER_SCHEMA,
        )
    )
    if response.stop_reason != "end_turn":
        msg = f"web reader stopped early ({response.stop_reason})"
        raise AgentOutputError(msg)
    return WebReading(
        claims=parse_answer(response.text, page.text),
        request_id=response.request_id,
        prompt_ref=prompt.ref,
    )
