"""The Marketing & Content department (#138): drafts that stay in the app.

It has no tools and can't post, send, publish or schedule anything: there
is no such path in the system (owner decision 2026-12-05). It works only
from the task thread and returns typed drafts, checked here:

* each draft has a fixed **kind** (post, email, article, page copy,
  outline), a title, the audience and channel the owner asked for, and a
  **body** of copy;
* a **cost** for its channel (ADR 0043 D3): a level the owner sees as a
  label, and short text that is shown only when it cites a source;
* every factual statement in the body is also listed in its **facts**,
  word for word, each citing the owner messages it comes from (rule 6).
  Code checks that each fact appears in the body, so the verifier checks
  the statements the owner will actually publish. Whether the body holds
  a factual statement that isn't listed is checked by the CEO (L3), not by
  code: that limit is recorded in ADR 0026;
* **questions** for the owner.

Service code verifies the facts (L0-L3), stores accepted drafts sealed,
and shows them; the owner edits, copies or discards them.
"""

from __future__ import annotations

import json
import re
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
    check_shape,
    clean_list,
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
from jarvis_agents.strategy_research import (
    COST_SCHEMA,
    MAX_QUESTION_CHARS,
    MAX_QUESTIONS,
    MAX_SOURCES,
    MAX_TEXT_CHARS,
    Cost,
    cited_sources,
    clean_questions,
    exact_fields,
    nonempty_text,
    parse_cost,
    sourced_questions,
)

PROMPT = "marketing_content"
MAX_SUMMARY_CHARS = 600
MAX_TITLE_CHARS = 120
MAX_LABEL_CHARS = 120
MAX_BODY_CHARS = 4000
MAX_DRAFTS = 3
MAX_FACTS = 10


class DraftKind(StrEnum):
    """What a draft is (owner decision 2026-12-05)."""

    POST = "post"
    EMAIL = "email"
    ARTICLE = "article"
    PAGE_COPY = "page_copy"
    OUTLINE = "outline"


_FACT_FIELDS = ("text", "sources")
_DRAFT_FIELDS = ("kind", "title", "audience", "channel", "cost", "body", "facts")

RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": text_field(MAX_SUMMARY_CHARS),
        "drafts": list_field(
            {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": [k.value for k in DraftKind]},
                    "title": text_field(MAX_TITLE_CHARS),
                    "audience": text_field(MAX_LABEL_CHARS),
                    "channel": text_field(MAX_LABEL_CHARS),
                    "cost": COST_SCHEMA,
                    # A body is never cut (a cut draft isn't usable, and its
                    # facts must be in it): its cap is stated and checked.
                    "body": text_field(MAX_BODY_CHARS),
                    "facts": list_field(
                        {
                            "type": "object",
                            "properties": {
                                "text": text_field(
                                    MAX_TEXT_CHARS, "Copied exactly from the body."
                                ),
                                "sources": list_field({"type": "string"}, MAX_SOURCES),
                            },
                            "required": list(_FACT_FIELDS),
                            "additionalProperties": False,
                        },
                        MAX_FACTS,
                    ),
                },
                "required": list(_DRAFT_FIELDS),
                "additionalProperties": False,
            },
            MAX_DRAFTS,
        ),
        "questions": list_field(text_field(MAX_QUESTION_CHARS), MAX_QUESTIONS),
    },
    "required": ["summary", "drafts", "questions"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Fact:
    """A factual statement from a draft's body, with its sources."""

    text: str
    sources: tuple[str, ...]


@dataclass(frozen=True)
class Draft:
    """One draft. ``body`` is copy for the owner to use; ``facts`` are the
    factual statements in it, each sourced."""

    kind: DraftKind
    title: str
    audience: str
    channel: str
    body: str
    facts: tuple[Fact, ...]
    # None only for a draft parsed before costs existed (ADR 0043 D3).
    cost: Cost | None = None


@dataclass(frozen=True)
class ContentResult:
    """A checked Marketing & Content result."""

    summary: str
    drafts: tuple[Draft, ...]
    questions: tuple[str, ...]
    request_id: uuid.UUID | None = None
    prompt_ref: str = ""
    # Questions dropped for carrying a figure the owner never gave (#174).
    dropped_questions: int = 0
    # Cost texts held back for citing nothing (ADR 0043 D3, rule 6).
    costs_held: int = 0

    def as_data(self, refs: Mapping[str, str] | None = None) -> str:
        """The result as JSON, for the CEO's review (code-serialised)."""
        refs = refs or {}
        return json.dumps(
            {
                "summary": self.summary,
                "drafts": [
                    {
                        "kind": d.kind.value,
                        "title": d.title,
                        "audience": d.audience,
                        "channel": d.channel,
                        **_cost_data(d, refs),
                        "body": d.body,
                        "facts": [
                            {
                                "text": f.text,
                                "sources": [refs.get(s, s) for s in f.sources],
                            }
                            for f in d.facts
                        ],
                    }
                    for d in self.drafts
                ],
                "questions": list(self.questions),
            },
            ensure_ascii=False,
            indent=1,
        )


def _cost_data(d: Draft, refs: Mapping[str, str]) -> dict[str, Any]:
    if d.cost is None:
        return {}
    return {
        "cost": {
            "level": d.cost.level.value,
            "text": d.cost.text,
            "sources": [refs.get(s, s) for s in d.cost.sources],
        }
    }


def _fact(raw: object, known: Mapping[str, str], body: str) -> Fact:
    data = exact_fields(raw, _FACT_FIELDS, "fact")
    # Never cut: a fact must be found word for word in the body.
    text = clean_text(data["text"], "fact text", MAX_TEXT_CHARS)
    if not text:
        msg = "fact text is empty"
        raise AgentOutputError(msg)
    # Word and number boundaries: "Churn was 4" isn't in "Churn was 40%".
    if not re.search(rf"(?<![\w.,]){re.escape(text)}(?![\w%])", body):
        msg = "a fact isn't in its draft's body"
        raise AgentOutputError(msg)
    return Fact(text=text, sources=cited_sources(data["sources"], known))


def _draft(raw: object, known: Mapping[str, str]) -> tuple[Draft, bool]:
    """A draft, and whether its cost text was held back."""
    data = exact_fields(raw, _DRAFT_FIELDS, "draft")
    try:
        kind = DraftKind(data["kind"])
    except ValueError:
        msg = "unknown draft kind"
        raise AgentOutputError(msg) from None
    body = clean_text(data["body"], "body", MAX_BODY_CHARS)
    if not body:
        msg = "body is empty"
        raise AgentOutputError(msg)
    # Facts are never dropped: a fact left out of the list would leave an
    # unchecked statement in a publishable body (rule 6). Too many is a
    # refusal, asked for once more (#614 review).
    facts = tuple(
        _fact(f, known, body) for f in clean_list(data["facts"], "facts", MAX_FACTS)
    )
    cost, held = parse_cost(data["cost"], known)
    draft = Draft(
        kind=kind,
        title=" ".join(nonempty_text(data["title"], "title", MAX_TITLE_CHARS).split()),
        audience=" ".join(clip(data["audience"], "audience", MAX_LABEL_CHARS).split()),
        channel=" ".join(clip(data["channel"], "channel", MAX_LABEL_CHARS).split()),
        body=body,
        facts=facts,
        cost=cost,
    )
    return draft, held


def parse_result(text: str, known_sources: Mapping[str, str]) -> ContentResult:
    """Check the department's JSON answer (see the module docstring)."""
    data = load_object(text, RESULT_SCHEMA["required"], "marketing content")
    check_shape(data, RESULT_SCHEMA)
    summary = clip(data["summary"], "summary", MAX_SUMMARY_CHARS)
    parsed = [
        _draft(d, known_sources) for d in take(data["drafts"], "drafts", MAX_DRAFTS)
    ]
    drafts = tuple(d for d, _ in parsed)
    questions = clean_questions(data["questions"])
    asked = len(data["questions"]) if isinstance(data["questions"], list) else 0
    if not (summary and (drafts or questions)):
        msg = "result has no summary, drafts or questions"
        raise AgentOutputError(msg)
    return ContentResult(
        summary=summary,
        drafts=drafts,
        questions=questions,
        # Statements posing as questions were dropped (#194).
        dropped_questions=max(asked - len(questions), 0),
        costs_held=sum(held for _, held in parsed),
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
) -> ContentResult:
    """Do one brief, like :func:`jarvis_agents.strategy_research.run`."""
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
    known = threads.owner_refs(thread)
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
        lambda text: parse_result(text, known),
        "marketing content",
    )
    owner_text = " ".join(m.text for m in thread if m.role == "user")
    questions = sourced_questions(result.questions, owner_text)
    return ContentResult(
        summary=result.summary,
        drafts=result.drafts,
        questions=questions,
        dropped_questions=result.dropped_questions
        + len(result.questions)
        - len(questions),
        request_id=response.request_id,
        prompt_ref=prompt.ref,
        costs_held=result.costs_held,
    )
