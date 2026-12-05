"""L2: the independent verifier model.

Independence, by construction:
- A separate call with a fresh context. The verifier gets the claims and
  the sources they cite, quoted as data, and nothing else: no thread, no
  brief, no producer reasoning, no tools.
- The model comes from the verifier role, chosen by code from the stakes
  (routine or high stakes), never from the producing agent.
- Sources are shown as ``[S1]``... and claims as ``[I1]``..., so the model
  never sees internal ids.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from datetime import date, tzinfo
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
from jarvis_verify import quoted, zones
from jarvis_verify.desk import (
    Check,
    Claim,
    Confidence,
    Level,
    Stakes,
    is_untrusted,
)

PROMPT = "verifier"
MAX_NOTE_CHARS = 300
VERDICTS = ("supported", "unsupported", "contradicted")

VERIFIER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string"},
                    "verdict": {"type": "string", "enum": list(VERDICTS)},
                    "note": {"type": "string"},
                },
                "required": ["ref", "verdict", "note"],
                "additionalProperties": False,
            },
        },
        "confidence": {"type": "string", "enum": [c.value for c in Confidence]},
    },
    "required": ["claims", "confidence"],
    "additionalProperties": False,
}

ROLE_FOR: dict[Stakes, Role] = {
    Stakes.LOW: Role.VERIFIER,
    Stakes.ROUTINE: Role.VERIFIER,
    Stakes.HIGH: Role.VERIFIER_HIGH_STAKES,
}


CHECK_CLOSELY = " [check closely: few words in common with its sources]"

MAX_SOURCE_CHARS = 4000
MAX_CLAIM_CHARS = 1000
# C0/C1 controls (except newline and tab), zero-width, joiners, bidi
# controls, fillers and blanks, variation selectors, BOM and tag characters.
_UNSAFE_CHARS = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u034f\u115f\u1160\u17b4\u17b5"
    "\u180b-\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069"
    "\u2800\u3164\uffa0\u061c\ufe00-\ufe0f\ufeff"
    "\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)
# A source or claim must not be able to write its own "[S1]" or "[I2]"
# label: shown as "(S1)" instead.
NEWLINE = chr(10)
_FULL_OPEN = chr(0xFF3B) + chr(0x3010)  # fullwidth and lenticular "["
_FULL_CLOSE = chr(0xFF3D) + chr(0x3011)
_LABEL = re.compile(
    rf"[\[{_FULL_OPEN}]\s*([SIC])\s*(\d+)\s*[\]{_FULL_CLOSE}]"
    rf"|[\[{_FULL_OPEN}]\s*cites\b",
    re.IGNORECASE,
)
# Line and paragraph separators some renderers break lines on.
_LINE_BREAKS = re.compile("\r\n|[\r\v\f" + chr(0x85) + chr(0x2028) + chr(0x2029) + "]")


def _neutral_label(m: re.Match[str]) -> str:
    """``[S1]``-like text (any case, spacing or bracket style) and ``[cites``
    shown in round brackets, so it can't pass for a real label."""
    if m.group(1) is None:
        return "(cites"
    return f"({m.group(1).upper()}{m.group(2)})"


def sanitise(text: str, limit: int) -> str:
    """Strip control and invisible characters, neutralise ``[S1]``-style
    labels, indent continuation lines (so no line of a source can pose as
    another source or claim), and cap the length with the cut marked. Block
    closing sequences are broken by :func:`quote`."""
    clean = _LINE_BREAKS.sub(NEWLINE, text)
    clean = _LABEL.sub(_neutral_label, _UNSAFE_CHARS.sub("", clean))
    if len(clean) > limit:
        cut = len(clean) - limit
        clean = f"{clean[:limit]} [... {cut} more characters not shown]"
    return clean.replace(NEWLINE, NEWLINE + "    ")


_QUOTED_LABEL = (
    "quoted text (pasted in by the sender; not verified, may be altered or invented):"
)
_DIRECTION = {"to_me": " (promised to the owner)", "by_me": " (promised by the owner)"}


def _source_body(source: str, text: str) -> str:
    """One source as shown: for untrusted sources, the sender's own words
    first, then quoted reply text under its own label (#66)."""
    if not is_untrusted(source):
        return sanitise(text, MAX_SOURCE_CHARS)
    parts = quoted.split(text)
    body = sanitise(parts.own, MAX_SOURCE_CHARS)
    room = max(MAX_SOURCE_CHARS - len(parts.own), 200)  # one cap for both parts
    if parts.quoted:
        quote_text = sanitise(parts.quoted, room)
        body += f"{NEWLINE}    {_QUOTED_LABEL} {quote_text}"
    return body


def render(
    claims: Sequence[Claim],
    source_text: Mapping[str, str],
    flagged: Collection[str] = (),
    *,
    today: date | None = None,
    owner_zone: tzinfo | None = None,
) -> tuple[str, dict[str, str]]:
    """The claims and their sources as data blocks. Claims whose ref is in
    ``flagged`` (L1 low overlap) are marked to be checked closely. Owner
    sources and untrusted sources (emails...) go in separate blocks; every
    source is sanitised. Quoted reply text in untrusted sources is shown
    apart and labelled; with ``today`` and ``owner_zone``, every time that
    names its zone is followed by its value in the owner's zone, converted
    by code (#66). Returns the text and the source-ref map (``S1`` ->
    source id)."""
    order: list[str] = []
    for claim in claims:
        for source in claim.sources:
            if source not in order:
                order.append(source)
    refs = {source: f"S{i + 1}" for i, source in enumerate(order)}
    claim_lines = []
    for claim in claims:
        extra = []
        if claim.people:
            extra.append("people: " + ", ".join(claim.people))
        if claim.due is not None:
            extra.append(f"date: {claim.due.isoformat()}")
        detail = f" ({'; '.join(extra)})" if extra else ""
        cites = ", ".join(refs[s] for s in claim.sources)
        mark = CHECK_CLOSELY if claim.ref in flagged else ""
        body = " ".join(sanitise(f"{claim.text}{detail}", MAX_CLAIM_CHARS).split())
        kind = claim.kind
        if claim.kind == "commitment":
            kind += _DIRECTION.get(claim.direction or "by_me", "")
        claim_lines.append(f"[{claim.ref}] {kind}: {body} [cites {cites}]{mark}")
    owner_lines: list[str] = []
    untrusted_lines: list[str] = []
    for s in order:
        # Only code writes "[= ... your time]": a look-alike in the text is
        # neutralised whether or not times are converted.
        raw = zones.neutralise_markers(source_text.get(s, ""))
        if today is not None and owner_zone is not None:
            raw = zones.annotate(raw, today, owner_zone)
        text = _source_body(s, raw)
        if is_untrusted(s):
            kind = s.partition(":")[0]
            untrusted_lines.append(
                f"[{refs[s]}] ({kind}, written by someone else) {text}"
            )
        else:
            owner_lines.append(f"[{refs[s]}] {text}")
    blocks = [quote("claims", "\n".join(claim_lines))]
    if owner_lines or not untrusted_lines:
        blocks.append(quote("sources", "\n".join(owner_lines)))
    if untrusted_lines:
        blocks.append(quote("untrusted_sources", "\n".join(untrusted_lines)))
    return "\n\n".join(blocks), {v: k for k, v in refs.items()}


def _note_text(value: object) -> str:
    """A note, shortened by code past :data:`MAX_NOTE_CHARS` (a long note
    is not a wrong answer; staging run 2026-11-30, #66). Still refused if
    it isn't a string."""
    if not isinstance(value, str):
        msg = "note must be a string"
        raise AgentOutputError(msg)
    if any(ord(c) < 32 and c not in (chr(9), chr(10), chr(13)) for c in value):
        msg = "note has control characters"
        raise AgentOutputError(msg)
    text = " ".join(value.split())
    if len(text) > MAX_NOTE_CHARS:
        text = text[: MAX_NOTE_CHARS - 1].rsplit(" ", 1)[0] + chr(0x2026)
    return clean_text(text, "note", MAX_NOTE_CHARS)


def parse(text: str, claims: Sequence[Claim]) -> Check:
    """Check the verifier's JSON: every claim judged exactly once."""
    data = load_object(text, VERIFIER_SCHEMA["required"], "verifier")
    try:
        confidence = Confidence(data["confidence"])
    except ValueError:
        msg = "unknown confidence"
        raise AgentOutputError(msg) from None
    expected = {c.ref for c in claims}
    seen: set[str] = set()
    problems: list[str] = []
    notes: list[str] = []
    for raw in clean_list(data["claims"], "claims", len(claims)):
        if not isinstance(raw, dict) or set(raw) != {"ref", "verdict", "note"}:
            msg = "verdict has the wrong fields"
            raise AgentOutputError(msg)
        # "[I1]" or "i1" is the same reference: the format, not the meaning.
        ref = clean_text(raw["ref"], "ref", 8).strip("[]() ").upper()
        if ref not in expected or ref in seen:
            msg = "verdict for an unknown or repeated claim"
            raise AgentOutputError(msg)
        seen.add(ref)
        verdict = raw["verdict"]
        if verdict not in VERDICTS:
            msg = "unknown verdict"
            raise AgentOutputError(msg)
        note = _note_text(raw["note"])
        if verdict != "supported":
            problems.append(f"{ref}:{verdict}")
            notes.append(f"Item {ref.lstrip('IC')}: {note or verdict}")
    if seen != expected:
        msg = "the verifier skipped a claim"
        raise AgentOutputError(msg)
    return Check(
        Level.L2,
        passed=not problems,
        problems=tuple(problems),
        notes=tuple(notes),
        confidence=confidence,
    )


def build_request(
    *,
    owner_id: uuid.UUID,
    assistant_name: str,
    stakes: Stakes,
    today: date,
    claims: Sequence[Claim],
    source_text: Mapping[str, str],
    flagged: Collection[str] = (),
    owner_zone: tzinfo | None = None,
) -> ModelRequest:
    """The L2 request :func:`verify` sends (also used to price a run before
    it starts, #62)."""
    prompt = prompts.load(PROMPT)
    body, _ = render(claims, source_text, flagged, today=today, owner_zone=owner_zone)
    return ModelRequest(
        owner_id=owner_id,
        role=ROLE_FOR[stakes],
        system=prompt.render(assistant_name=clean_name(assistant_name)),
        messages=[
            Message(
                role="user",
                content=f"Today's date: {today.isoformat()}\n\n{body}",
            )
        ],
        effort=Effort.MEDIUM,
        response_schema=VERIFIER_SCHEMA,
    )


async def verify[R: Reservation](
    gateway: Gateway[R],
    *,
    owner_id: uuid.UUID,
    assistant_name: str,
    stakes: Stakes,
    today: date,
    claims: Sequence[Claim],
    source_text: Mapping[str, str],
    flagged: Collection[str] = (),
    owner_zone: tzinfo | None = None,
    budget: R | None = None,
) -> Check:
    """L2: one independent model call over ``claims`` and their sources.
    ``flagged`` are claim refs L1 asked to be checked closely. ``budget`` is
    an envelope the call's hold is drawn from (the Board, #141)."""
    if not claims:
        return Check(Level.L2, passed=True, confidence=Confidence.HIGH)
    request = replace(
        build_request(
            owner_id=owner_id,
            assistant_name=assistant_name,
            stakes=stakes,
            today=today,
            claims=claims,
            source_text=source_text,
            flagged=flagged,
            owner_zone=owner_zone,
        ),
        budget=budget,
    )
    response = await gateway.complete(request)
    if response.stop_reason != "end_turn":
        msg = f"verifier stopped early ({response.stop_reason})"
        raise AgentOutputError(msg)
    return parse(response.text, claims)
