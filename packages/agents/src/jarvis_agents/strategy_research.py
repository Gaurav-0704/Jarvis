"""The Strategy & Research department (#134): research from the owner's material.

It has no tools, can't fetch anything and writes nothing. It works only
from the task thread (the owner's messages, captures and pasted text).
Its result is typed and checked here:

* **findings**: one factual claim each, citing the owner messages it comes
  from (rule 6);
* **options**: choices the owner is weighing, each a short name and pro
  and con **points**, every point citing its sources;
* **questions** for the owner, including what would need live web research
  (not available until Phase 5 slice 3).

Any unknown field, a finding or point with no source, a source that isn't
an owner message in this thread, or oversize text refuses the whole answer
(:mod:`jarvis_agents.output`). Service code verifies (L0-L3) and renders it.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any

from jarvis_agents import prompts
from jarvis_agents import thread as threads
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

PROMPT = "strategy_research"
MAX_SUMMARY_CHARS = 600
MAX_TEXT_CHARS = 400
MAX_OPTION_NAME_CHARS = 80
MAX_FINDINGS = 12
MAX_OPTIONS = 5
MAX_POINTS = 6
MAX_QUESTIONS = 5
MAX_QUESTION_CHARS = 200
MAX_SOURCES = 5


class ResearchKind(StrEnum):
    """What a business task may produce (its scope kinds, #132): research
    from Strategy & Research, drafts from Marketing & Content (#138)."""

    FINDING = "finding"
    OPTION = "option"
    DRAFT = "draft"


class Stance(StrEnum):
    """Whether a point argues for or against its option."""

    PRO = "pro"
    CON = "con"


_STRINGS = {"type": "array", "items": {"type": "string"}}
_FINDING_FIELDS = ("text", "sources")
_POINT_FIELDS = ("stance", "text", "sources")
_OPTION_FIELDS = ("name", "points")

RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "sources": _STRINGS},
                "required": list(_FINDING_FIELDS),
                "additionalProperties": False,
            },
        },
        "options": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "points": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "stance": {
                                    "type": "string",
                                    "enum": [s.value for s in Stance],
                                },
                                "text": {"type": "string"},
                                "sources": _STRINGS,
                            },
                            "required": list(_POINT_FIELDS),
                            "additionalProperties": False,
                        },
                    },
                },
                "required": list(_OPTION_FIELDS),
                "additionalProperties": False,
            },
        },
        "questions": _STRINGS,
    },
    "required": ["summary", "findings", "options", "questions"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Finding:
    """One factual claim. ``sources`` are source ids (``message:<id>``...)."""

    text: str
    sources: tuple[str, ...]


@dataclass(frozen=True)
class Point:
    """One argument for or against an option, with its sources."""

    stance: Stance
    text: str
    sources: tuple[str, ...]


@dataclass(frozen=True)
class Option:
    """A choice the owner is weighing. Its name is a label, not a claim;
    every point carries sources."""

    name: str
    points: tuple[Point, ...]


@dataclass(frozen=True)
class ResearchResult:
    """A checked Strategy & Research result."""

    summary: str
    findings: tuple[Finding, ...]
    options: tuple[Option, ...]
    questions: tuple[str, ...]
    request_id: uuid.UUID | None = None
    prompt_ref: str = ""

    def as_data(self, refs: Mapping[str, str] | None = None) -> str:
        """The result as JSON, for the CEO's review (code-serialised).
        ``refs`` maps source ids back to the refs the reviewer sees."""
        refs = refs or {}

        def cite(sources: Sequence[str]) -> list[str]:
            return [refs.get(s, s) for s in sources]

        return json.dumps(
            {
                "summary": self.summary,
                "findings": [
                    {"text": f.text, "sources": cite(f.sources)} for f in self.findings
                ],
                "options": [
                    {
                        "name": o.name,
                        "points": [
                            {
                                "stance": p.stance.value,
                                "text": p.text,
                                "sources": cite(p.sources),
                            }
                            for p in o.points
                        ],
                    }
                    for o in self.options
                ],
                "questions": list(self.questions),
            },
            ensure_ascii=False,
            indent=1,
        )


def clean_questions(raw: object) -> tuple[str, ...]:
    """Questions for the owner: at most :data:`MAX_QUESTIONS`, each one
    short and ending in "?". They are shown unverified, so their shape is
    kept tight: a statement posing as a question is refused (#174)."""
    out: list[str] = []
    for x in clean_list(raw, "questions", MAX_QUESTIONS):
        q = " ".join(clean_text(x, "question", MAX_QUESTION_CHARS).split())
        if not q:
            continue
        if not q.endswith("?"):
            msg = "a question must end with a question mark"
            raise AgentOutputError(msg)
        out.append(q)
    return tuple(out)


def exact_fields(raw: object, names: Sequence[str], what: str) -> dict[str, Any]:
    """``raw`` as a dict with exactly ``names``, or refuse."""
    if not isinstance(raw, dict) or set(raw) != set(names):
        msg = f"{what} has the wrong fields"
        raise AgentOutputError(msg)
    return raw


def nonempty_text(raw: object, what: str, limit: int) -> str:
    """A clean, non-empty string of at most ``limit`` chars."""
    text = clean_text(raw, what, limit)
    if not text:
        msg = f"{what} is empty"
        raise AgentOutputError(msg)
    return text


def cited_sources(raw: object, known: Mapping[str, str]) -> tuple[str, ...]:
    """1-5 cited refs, each an owner message the agent was shown, mapped to
    source ids (rule 6)."""
    cited = tuple(
        clean_text(s, "source", 80) for s in clean_list(raw, "sources", MAX_SOURCES)
    )
    if not cited:
        msg = "a finding or point cites no source"
        raise AgentOutputError(msg)
    if not set(cited) <= set(known):
        msg = "cites a message that isn't the owner's in this thread"
        raise AgentOutputError(msg)
    return tuple(dict.fromkeys(known[s] for s in cited))


def _finding(raw: object, known: Mapping[str, str]) -> Finding:
    data = exact_fields(raw, _FINDING_FIELDS, "finding")
    return Finding(
        text=nonempty_text(data["text"], "finding text", MAX_TEXT_CHARS),
        sources=cited_sources(data["sources"], known),
    )


def _point(raw: object, known: Mapping[str, str]) -> Point:
    data = exact_fields(raw, _POINT_FIELDS, "point")
    try:
        stance = Stance(data["stance"])
    except ValueError:
        msg = "unknown stance"
        raise AgentOutputError(msg) from None
    return Point(
        stance=stance,
        text=nonempty_text(data["text"], "point text", MAX_TEXT_CHARS),
        sources=cited_sources(data["sources"], known),
    )


def _option(raw: object, known: Mapping[str, str]) -> Option:
    data = exact_fields(raw, _OPTION_FIELDS, "option")
    name = " ".join(
        nonempty_text(data["name"], "option name", MAX_OPTION_NAME_CHARS).split()
    )
    points = tuple(
        _point(p, known) for p in clean_list(data["points"], "points", MAX_POINTS)
    )
    if not points:
        msg = "an option has no points"
        raise AgentOutputError(msg)
    return Option(name=name, points=points)


def parse_result(text: str, known_sources: Mapping[str, str]) -> ResearchResult:
    """Check the department's JSON answer.

    ``known_sources`` maps the refs of the owner messages the department
    was shown to their source ids. Findings and points come back citing
    source ids; anything citing something else is refused (rule 6).
    """
    data = load_object(text, RESULT_SCHEMA["required"], "strategy research")
    summary = clean_text(data["summary"], "summary", MAX_SUMMARY_CHARS)
    findings = tuple(
        _finding(f, known_sources)
        for f in clean_list(data["findings"], "findings", MAX_FINDINGS)
    )
    options = tuple(
        _option(o, known_sources)
        for o in clean_list(data["options"], "options", MAX_OPTIONS)
    )
    names = [o.name.casefold() for o in options]
    if "none" in names:  # "none" is the Board's "no pick" (#141)
        msg = "an option can't be named none"
        raise AgentOutputError(msg)
    if len(set(names)) != len(names):
        msg = "two options have the same name"
        raise AgentOutputError(msg)
    questions = clean_questions(data["questions"])
    if not (summary and (findings or options or questions)):
        msg = "result has no summary, findings, options or questions"
        raise AgentOutputError(msg)
    return ResearchResult(
        summary=summary, findings=findings, options=options, questions=questions
    )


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
) -> ResearchResult:
    """Do one brief. ``today`` is the date in the owner's ``time_zone``;
    ``notes`` are the CEO's or the desk's revision notes, if any."""
    prompt = prompts.load(PROMPT)
    parts = [
        f"Today's date: {today.isoformat()} "
        f"(time zone {clean_text(time_zone, 'time_zone', 64)})",
        quote("scope", scope),
        quote("brief", brief),
    ]
    if notes:
        parts.append(quote("revision_notes", notes))
    parts.append(threads.render(thread))
    response = await gateway.complete(
        ModelRequest(
            owner_id=owner_id,
            role=Role.DEPARTMENT,
            system=prompt.render(assistant_name=clean_name(assistant_name)),
            messages=[Message(role="user", content="\n\n".join(parts))],
            effort=Effort.MEDIUM,
            response_schema=RESULT_SCHEMA,
        )
    )
    if response.stop_reason != "end_turn":
        msg = f"strategy research stopped early ({response.stop_reason})"
        raise AgentOutputError(msg)
    result = parse_result(response.text, threads.owner_refs(thread))
    return ResearchResult(
        summary=result.summary,
        findings=result.findings,
        options=result.options,
        questions=result.questions,
        request_id=response.request_id,
        prompt_ref=prompt.ref,
    )
