"""The Strategy & Research department (#134): research from the owner's material.

It has no tools, can't fetch anything and writes nothing. It works only
from the task thread (the owner's messages, captures and pasted text).
Its result is typed and checked here:

* **findings**: one factual claim each, citing the owner messages it comes
  from (rule 6);
* **options**: choices the owner is weighing, each a short name and pro
  and con **points**, every point citing its sources;
* **questions** for the owner;
* **pages** (Phase 5 slice 3b, ADR 0029): at most five web pages the
  department would like to read, only while no web text has entered the
  task. Code checks each against the fetch rules and makes one approval
  card; nothing is fetched unless the owner signs it.

Web findings (claims the quarantined web reader took from pages the owner
approved) are shown as untrusted data, cited as ``W1``... and mapped to
``web:<page id>`` sources: statements by a site, never by the owner. The
department sees the reader's checked claim sentences only, capped and
filtered; never page text or quotes (those go to the verifier alone).

Any unknown field, a finding or point with no source, a source that isn't
an owner message in this thread, or oversize text refuses the whole answer
(:mod:`jarvis_agents.output`). Service code verifies (L0-L3) and renders it.
"""

from __future__ import annotations

import json
import re
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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
    clip_question,
    list_field,
    load_object,
    quote,
    take,
    text_field,
)
from jarvis_agents.personal_ceo import PlanCost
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
MAX_PAGES = 5
MAX_PAGE_CHARS = 300
MAX_COST_CHARS = 200
# An option's cost level: the same four labels as a plan's cost (ADR 0043).
CostLevel = PlanCost
# Free first (ADR 0043 D3): options are shown in this order, keeping the
# model's order within a level. Unknown sorts last and is treated as paid.
COST_ORDER = {
    CostLevel.FREE: 0,
    CostLevel.METERED: 1,
    CostLevel.PAID: 2,
    CostLevel.UNKNOWN: 3,
}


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


# Sizes are stated in each field's description (the API can't enforce
# them); code keeps the first entries and cuts long text (#614).
_SOURCES = list_field({"type": "string"}, MAX_SOURCES)
_TEXT = text_field(MAX_TEXT_CHARS)
_FINDING_FIELDS = ("text", "sources")
_POINT_FIELDS = ("stance", "text", "sources")
_OPTION_FIELDS = ("name", "points", "cost", "free_alternative")
_COST_FIELDS = ("level", "text", "sources")
_FREE_FIELDS = ("text", "sources")
# One cost, for an option or a draft (ADR 0043 D3).
COST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "level": {"type": "string", "enum": [c.value for c in CostLevel]},
        "text": text_field(MAX_COST_CHARS),
        "sources": _SOURCES,
    },
    "required": list(_COST_FIELDS),
    "additionalProperties": False,
}

RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": text_field(MAX_SUMMARY_CHARS),
        "findings": list_field(
            {
                "type": "object",
                "properties": {"text": _TEXT, "sources": _SOURCES},
                "required": list(_FINDING_FIELDS),
                "additionalProperties": False,
            },
            MAX_FINDINGS,
        ),
        "options": list_field(
            {
                "type": "object",
                "properties": {
                    "name": text_field(MAX_OPTION_NAME_CHARS),
                    "points": {
                        **list_field(
                            {
                                "type": "object",
                                "properties": {
                                    "stance": {
                                        "type": "string",
                                        "enum": [s.value for s in Stance],
                                    },
                                    "text": _TEXT,
                                    "sources": _SOURCES,
                                },
                                "required": list(_POINT_FIELDS),
                                "additionalProperties": False,
                            },
                            MAX_POINTS,
                        ),
                        "minItems": 1,
                    },
                    "cost": COST_SCHEMA,
                    "free_alternative": {
                        "anyOf": [
                            {
                                "type": "object",
                                "properties": {"text": _TEXT, "sources": _SOURCES},
                                "required": list(_FREE_FIELDS),
                                "additionalProperties": False,
                            },
                            {"type": "null"},
                        ]
                    },
                },
                "required": list(_OPTION_FIELDS),
                "additionalProperties": False,
            },
            MAX_OPTIONS,
        ),
        "questions": list_field(text_field(MAX_QUESTION_CHARS), MAX_QUESTIONS),
        # Optional (slice 3b): pages to ask the owner to approve reading.
        "pages": list_field({"type": "string"}, MAX_PAGES),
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
class Cost:
    """What an option would cost the owner (ADR 0043 D3). ``level`` is a
    label; ``text`` is a claim (verified when it has sources). An amount
    without a source is held back by code: ``text`` is then empty."""

    level: CostLevel
    text: str = ""
    sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class FreeWay:
    """A sourced zero-cost way to get what a non-free option gives."""

    text: str
    sources: tuple[str, ...]


@dataclass(frozen=True)
class Option:
    """A choice the owner is weighing. Its name is a label, not a claim;
    every point carries sources. ``cost`` is None only for results stored
    before costs existed (they render as before)."""

    name: str
    points: tuple[Point, ...]
    cost: Cost | None = None
    free_alternative: FreeWay | None = None


@dataclass(frozen=True)
class ResearchResult:
    """A checked Strategy & Research result."""

    summary: str
    findings: tuple[Finding, ...]
    options: tuple[Option, ...]
    questions: tuple[str, ...]
    request_id: uuid.UUID | None = None
    prompt_ref: str = ""
    # Pages the department asks to read (unchecked strings; the core checks
    # them with the fetch rules). Empty unless pages were allowed.
    pages: tuple[str, ...] = ()
    # Questions dropped for carrying a figure the owner never gave (#174).
    dropped_questions: int = 0
    # Cost texts held back for an amount with no source (ADR 0043 D3).
    costs_held: int = 0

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
                        **_cost_data(o, cite),
                    }
                    for o in self.options
                ],
                "questions": list(self.questions),
            },
            ensure_ascii=False,
            indent=1,
        )


def _cost_data(o: Option, cite: Any) -> dict[str, Any]:
    """An option's cost fields as JSON (none for an old stored result)."""
    if o.cost is None:
        return {}
    free = o.free_alternative
    return {
        "cost": {
            "level": o.cost.level.value,
            "text": o.cost.text,
            "sources": cite(o.cost.sources),
        },
        "free_alternative": None
        if free is None
        else {"text": free.text, "sources": cite(free.sources)},
    }


def clean_questions(raw: object) -> tuple[str, ...]:
    """Questions for the owner: at most :data:`MAX_QUESTIONS`, each one
    short and ending in "?". They are shown unverified, so their shape is
    kept tight: a statement posing as a question is dropped (#174, #194)."""
    out: list[str] = []
    for x in take(raw, "questions", MAX_QUESTIONS):
        q = " ".join(clip_question(x, "question", MAX_QUESTION_CHARS).split())
        if not q:
            continue
        if not q.endswith("?"):
            # A statement posing as a question is dropped, not shown, and
            # the rest of the result stands (#194; it used to refuse all).
            continue
        out.append(q)
    return tuple(out)


_FIGURE = re.compile(r"\d[\d.,]*")


_YEAR = re.compile(r"(?:19|20)\d\d")
# Words that make a figure an amount, a rate or a count: never a time.
_UNIT_WORDS = re.compile(
    r"\s*(?:%|pct\b|per\s*cent\b|percent\b|bps\b|basis\s+points?\b|bn\b|mn\b"
    r"|million\b|billion\b|thousand\b|[kmb]\b|dollars?\b|euros?\b|pounds?\b"
    r"|yen\b|rupees?\b|francs?\b)",
    re.IGNORECASE,
)
# Currency codes, any case (review of #355): an explicit ISO list, plus any
# upper-case three-letter code.
_CODE = re.compile(
    r"\s*(?:(?i:usd|eur|gbp|inr|jpy|cny|chf|cad|aud|nzd|sgd|hkd|sek|nok|dkk"
    r"|brl|mxn|zar|krw|rub)|[A-Z]{3})\b"
)
# A year is a time only as a whole time phrase (review of #355, fail closed):
# right after one of these words or a quarter label ...
_TIME_BEFORE = re.compile(
    r"(?:\b(?:in|since|during|until|before|after|by)|\bq[1-4]"
    # the second year of "in 2026 or 2027"
    r"|\b(?:in|since|during|until|before|after|by)\s+(?:q[1-4]\s+)?(?:19|20)\d\d"
    r"\s+(?:and|or|to))\s+$",
    re.IGNORECASE,
)
# ... and followed by the end, punctuation, or and/or/to and another year.
_TIME_AFTER = re.compile(
    r"\s*(?:$|[?.!,;:)]|(?:and|or|to)\s+(?:q[1-4]\s+)?(?:19|20)\d\d\b)",
    re.IGNORECASE,
)


def _symbol_next_to(before: str, after: str) -> bool:
    """A currency symbol (Unicode Sc) or a letter right against the figure."""
    left = before.rstrip()[-1:] if before.rstrip() else ""
    right = after[:1]
    return bool(
        (left and unicodedata.category(left) == "Sc")
        or (right and (unicodedata.category(right) == "Sc" or right.isalpha()))
    )


def _needs_source(question: str, start: int, end: int, figure: str) -> bool:
    """Whether a figure in a question needs a source in the owner's words.
    Exempt, as names of a time: a quarter label (Q4), and a year that is a
    whole time phrase: after in/since/during/until/before/after/by or a
    quarter label, and followed by the end, punctuation, or and/or/to and
    another year ("in 2026?", "by Q4 2026,", "from 2026 to 2027"). Anything
    else is treated as an amount and needs a source: fail closed (review of
    #355). A currency symbol, unit, code or attached letter always does."""
    before, after = question[:start], question[end:]
    if _symbol_next_to(before, after) or _UNIT_WORDS.match(after) or _CODE.match(after):
        return True
    if before[-1:] in ("Q", "q") and len(figure) == 1:
        return False  # a quarter label names a time
    return not (
        _YEAR.fullmatch(figure)
        and _TIME_BEFORE.search(before)
        and _TIME_AFTER.match(after)
    )


def sourced_questions(questions: Sequence[str], owner_text: str) -> tuple[str, ...]:
    """Questions are shown unverified, so a figure in one could smuggle an
    unsourced fact (#174): keep a question only if every figure that needs a
    source is in the owner's own messages. Years and quarter labels pass;
    money and percentages never do without a source. Others are dropped."""
    said = {f.rstrip(".,") for f in _FIGURE.findall(owner_text)}

    def ok(q: str) -> bool:
        for m in _FIGURE.finditer(q):
            figure = m.group().rstrip(".,")
            end = m.start() + len(figure)  # punctuation after it stays "after"
            if _needs_source(q, m.start(), end, figure) and figure not in said:
                return False
        return True

    return tuple(q for q in questions if ok(q))


def exact_fields(raw: object, names: Sequence[str], what: str) -> dict[str, Any]:
    """``raw`` as a dict with exactly ``names``, or refuse."""
    if not isinstance(raw, dict) or set(raw) != set(names):
        msg = f"{what} has the wrong fields"
        raise SuspectOutputError(msg)
    return raw


def nonempty_text(raw: object, what: str, limit: int) -> str:
    """A clean, non-empty string, cut at a word past ``limit`` chars (#614)."""
    text = clip(raw, what, limit)
    if not text:
        msg = f"{what} is empty"
        raise AgentOutputError(msg)
    return text


def cited_sources(raw: object, known: Mapping[str, str]) -> tuple[str, ...]:
    """1-5 cited refs, each an owner message the agent was shown, mapped to
    source ids (rule 6)."""
    cited = tuple(
        clean_text(s, "source", 80) for s in take(raw, "sources", MAX_SOURCES)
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


def parse_cost(raw: object, known: Mapping[str, str]) -> tuple[Cost, bool]:
    """An option's or a draft's cost, and whether its text was held back.

    The level is the model's word, so it counts only with cited text: with
    no cited text it becomes ``unknown`` for sorting, the free-way check
    and the label alike (rule 6). Cost text with no source is held back,
    never shown. Whether a cited amount is really in its source is the
    verifier's job (L2), like any claim."""
    data = exact_fields(raw, _COST_FIELDS, "cost")
    try:
        level = CostLevel(data["level"])
    except (ValueError, TypeError):
        msg = "unknown cost level"
        raise AgentOutputError(msg) from None
    text = " ".join(clip(data["text"], "cost text", MAX_COST_CHARS).split())
    cited = tuple(
        clean_text(s, "source", 80)
        for s in take(data["sources"], "sources", MAX_SOURCES)
    )
    if not set(cited) <= set(known):
        msg = "cites a message that isn't the owner's in this thread"
        raise AgentOutputError(msg)
    sources = tuple(dict.fromkeys(known[s] for s in cited))
    if not (text and sources):
        return Cost(CostLevel.UNKNOWN, "", ()), bool(text)
    return Cost(level, text, sources), False


def _free_way(raw: object, known: Mapping[str, str]) -> FreeWay | None:
    if raw is None:
        return None
    data = exact_fields(raw, _FREE_FIELDS, "free alternative")
    return FreeWay(
        text=nonempty_text(data["text"], "free alternative", MAX_TEXT_CHARS),
        sources=cited_sources(data["sources"], known),
    )


def free_first(options: Sequence[Option]) -> tuple[Option, ...]:
    """Options free first (free, metered, paid, unknown), keeping the
    model's order within a level; old options without a cost keep theirs."""
    return tuple(
        sorted(
            options,
            key=lambda o: 0 if o.cost is None else COST_ORDER[o.cost.level],
        )
    )


def _option(raw: object, known: Mapping[str, str]) -> Option:
    return _option_and_held(raw, known)[0]


def _option_and_held(raw: object, known: Mapping[str, str]) -> tuple[Option, bool]:
    data = exact_fields(raw, _OPTION_FIELDS, "option")
    name = " ".join(
        nonempty_text(data["name"], "option name", MAX_OPTION_NAME_CHARS).split()
    )
    points = tuple(_point(p, known) for p in take(data["points"], "points", MAX_POINTS))
    if not points:
        msg = "an option has no points"
        raise AgentOutputError(msg)
    cost, held = parse_cost(data["cost"], known)
    return (
        Option(
            name=name,
            points=points,
            cost=cost,
            free_alternative=_free_way(data["free_alternative"], known),
        ),
        held,
    )


@dataclass(frozen=True)
class WebSource:
    """One read page: its ref (``W1``), source id (``web:<page id>``), site
    and the reader's checked claims as (sentence, exact quote). Only the
    sentences reach the department (:func:`render_web`); the quotes go to
    the verifier."""

    label: str
    source_id: str
    host: str
    claims: tuple[tuple[str, str], ...]


MAX_WEB_CLAIM_CHARS = 200
_SHOWN = re.compile(r"[^A-Za-z0-9 .,;:%$()'/+-]")


def shown_claim(text: str) -> str:
    """A reader's claim as the department sees it: printable plain
    characters only (quotes, brackets, angle brackets and the like become
    spaces), whitespace collapsed, capped."""
    return " ".join(_SHOWN.sub(" ", text).split())[:MAX_WEB_CLAIM_CHARS]


def render_web(web: Sequence[WebSource]) -> str:
    """The web findings as an untrusted data block (code-written lines):
    the reader's claim sentences only, never page text."""
    lines: list[str] = []
    for w in web:
        lines.append(
            f"[{w.label}] untrusted: what the site {w.host} says (not the owner)"
        )
        lines += [f"  - {shown_claim(text)}" for text, _ in w.claims] or [
            "  - (read; nothing usable found)"
        ]
    return quote("web_findings", "\n".join(lines))


def _pages(raw: object) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            clean_text(p, "page", MAX_PAGE_CHARS) for p in take(raw, "pages", MAX_PAGES)
        )
    )


def parse_result(
    text: str, known_sources: Mapping[str, str], *, pages_allowed: bool = False
) -> ResearchResult:
    """Check the department's JSON answer.

    ``known_sources`` maps the refs the department was shown (owner
    messages, web findings) to their source ids. Findings and points come
    back citing source ids; anything citing something else is refused
    (rule 6). ``pages`` is optional; it is kept only when ``pages_allowed``
    (no web text in the task yet), else dropped.
    """
    try:
        data = load_object(
            text, [*RESULT_SCHEMA["required"], "pages"], "strategy research"
        )
    except AgentOutputError:
        data = load_object(text, RESULT_SCHEMA["required"], "strategy research")
        data["pages"] = []
    check_shape(data, RESULT_SCHEMA)
    pages = _pages(data["pages"])
    summary = clip(data["summary"], "summary", MAX_SUMMARY_CHARS)
    findings = tuple(
        _finding(f, known_sources)
        for f in take(data["findings"], "findings", MAX_FINDINGS)
    )
    parsed = [
        _option_and_held(o, known_sources)
        for o in take(data["options"], "options", MAX_OPTIONS)
        # An option with no points has nothing to weigh: it is dropped,
        # and the rest of the result stands (#614; it used to refuse all).
        if not (isinstance(o, dict) and o.get("points") == [])
    ]
    options = free_first([o for o, _ in parsed])
    costs_held = sum(held for _, held in parsed)
    names = [o.name.casefold() for o in options]
    if "none" in names:  # "none" is the Board's "no pick" (#141)
        msg = "an option can't be named none"
        raise AgentOutputError(msg)
    if len(set(names)) != len(names):
        msg = "two options have the same name"
        raise AgentOutputError(msg)
    questions = clean_questions(data["questions"])
    asked = len(data["questions"]) if isinstance(data["questions"], list) else 0
    if not (summary and (findings or options or questions)):
        msg = "result has no summary, findings, options or questions"
        raise AgentOutputError(msg)
    check_free_first(options, questions)
    return ResearchResult(
        summary=summary,
        findings=findings,
        options=options,
        questions=questions,
        pages=pages if pages_allowed else (),
        # Statements posing as questions were dropped (#194).
        dropped_questions=max(asked - len(questions), 0),
        costs_held=costs_held,
    )


def check_free_first(options: Sequence[Option], questions: Sequence[str]) -> None:
    """Free first (ADR 0043 D3, L0): an option that isn't free needs a
    sourced free way, or a question saying why none was found. Unknown
    counts as paid, so it can't skip the check. Run again after questions
    are dropped, so a dropped question can't stand in for one."""
    if not questions and any(
        o.cost is not None
        and o.cost.level is not CostLevel.FREE
        and o.free_alternative is None
        for o in options
    ):
        msg = "an option that costs money needs a free way or a question"
        raise AgentOutputError(msg)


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
    web: Sequence[WebSource] = (),
    pages_allowed: bool = False,
) -> ResearchResult:
    """Do one brief. ``today`` is the date in the owner's ``time_zone``;
    ``notes`` are the CEO's or the desk's revision notes, if any; ``web``
    are the task's read pages; ``pages_allowed`` says the department may
    ask to read pages (no web text in the task yet)."""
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
    if web:
        parts.append(render_web(web))
    parts.append(
        "Pages: you may name up to 5 web pages to read."
        if pages_allowed
        else "Pages: leave pages empty."
    )
    known = {**threads.owner_refs(thread), **{w.label: w.source_id for w in web}}
    owner_text = " ".join(m.text for m in thread if m.role == "user")

    def check(text: str) -> tuple[ResearchResult, tuple[str, ...]]:
        result = parse_result(text, known, pages_allowed=pages_allowed)
        questions = sourced_questions(result.questions, owner_text)
        check_free_first(result.options, questions)
        return result, questions

    (result, questions), response = await complete_checked(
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
        "strategy research",
    )
    return ResearchResult(
        summary=result.summary,
        findings=result.findings,
        options=result.options,
        questions=questions,
        dropped_questions=result.dropped_questions
        + len(result.questions)
        - len(questions),
        request_id=response.request_id,
        prompt_ref=prompt.ref,
        pages=result.pages,
        costs_held=result.costs_held,
    )
