"""The Business CEO's turn on a task (#133, #134, #138, #141).

A task the router handed to the Business CEO (``tasks.ceo = 'business'``)
is worked here instead of by the Personal CEO. Everything around the work
is shared with :mod:`jarvis_core.personal`: the run row, heartbeat, pass
limit, deadline, kill-switch gate check before every model call, and no
transaction open during a model call. Only the steps differ.

**A department turn:**

1. The Business CEO plans (``agent:business_ceo``): it asks the owner a
   question, or activates Strategy & Research or Marketing & Content.
2. The department works the brief from the thread only (no tools, no web).
3. Scope guard: entries of a kind the task didn't ask for (finding, option,
   draft) are held back (not shown, not verified, not stored), audited as
   ``scope.blocked`` with codes only, and counted in the reply. If nothing
   is left, the department is told why once.
4. A result with no claims at all (only questions) is shown as unverified
   questions, with no verifier or CEO call (#174).
5. Verification desk: L0 and L1 in code, then L2 (routine stakes), on every
   finding, option point and draft fact as its own claim. A failure goes
   back as revision notes (one revision at most).
6. The Business CEO reviews (L3). On accept, code renders the result (only
   that message carries the verification) and stores what is kept: a
   research result for the Board to be asked about later, or the drafts.

**A Board turn** (the owner's message is exactly "Ask the board"; code
decides, owner decision 2026-12-05): the Board reads the task's latest
accepted research, if it has two or more options and its whole worst case
(six member calls, the verifier, the CEO review) can be held up front as one
envelope, released on every way out. One request runs at most one Board.
Three members write independent views, then one rebuttal
round (:mod:`jarvis_agents.board`); code works out the pick and dissents;
every point is verified (L0-L2) and the Business CEO reviews it (L3). The
Board never replaces L2 and never re-runs.

Every audit entry holds ids, counts, codes, verdicts and prompt versions
only; never message, result or draft text.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

import anyio.from_thread
from jarvis_verify import Check, Claim, Level, l0, l1, report, verify
from sqlalchemy import select

from jarvis_agents import (
    board,
    business_ceo,
    departments,
    marketing_content,
    prompts,
    strategy_research,
)
from jarvis_agents.departments import BUSINESS_CEO_ACTOR, Ceo, Department
from jarvis_agents.gateway import BudgetExceededError, Gateway
from jarvis_agents.marketing_content import ContentResult
from jarvis_agents.personal_ceo import CeoPlan, Verdict
from jarvis_agents.roles import Role
from jarvis_agents.strategy_research import Cost as OptionCost
from jarvis_agents.strategy_research import (
    CostLevel,
    Finding,
    FreeWay,
    Option,
    Point,
    ResearchKind,
    ResearchResult,
    Stance,
)
from jarvis_agents.thread import ThreadMessage
from jarvis_agents.thread import render as threads_render
from jarvis_core import audit, plan_cost, verification, web_research
from jarvis_core.audit import ref
from jarvis_core.db.models import (
    AuditLogEntry,
    BusinessResult,
    ContentDraft,
    Message,
    Task,
    Verification,
)
from jarvis_core.orchestrator import BUDGET_REACHED, PAUSED_MID_RUN, assistant_name
from jarvis_core.personal import (
    MAX_REVISIONS,
    NO_USABLE_RESULT,
    NOT_ACCEPTED,
    QUESTIONS_HEADER,
    REPLY_NOT_VERIFIED,
    STAKES,
    SYSTEM_ACTOR,
    VERIFIER_ACTOR,
    _Paused,
    _Run,
    _Stop,
    _store_round,
    _thread,
    ask_first,
    budget_line,
    new_turn,
    take_resumed,
    within_confirmed,
)
from jarvis_guardian.dlp import Ref

SUBJECT = "business_result"
BOARD_SUBJECT = "board_result"
# What Business replies and department questions are checked for (#327,
# #339): claims to have sent email or messages, booked anything, or posted.
# Reading claims aren't checked: its work is about markets, customers and
# material the owner gives it, where "reviews" or "threads" are just words.
BUSINESS_CHECKED = ("email_send", "messages", "bookings", "posts")
# Business work speaks of bookings, Slack and DMs as plain words ("bookings
# fell 10%"): for these only a result phrasing ("Table booked for 7") counts.
# And "we" is the owner's business ("we emailed the prospects"), not the
# assistant.
BUSINESS_CHECK: dict[str, Any] = {"owner_we": True, "strict": ("messages", "bookings")}
BOARD_ACTOR = "agent:board"
# One Board point as data at its largest: option name, stance, text, five
# source refs and JSON keys (sizes the CEO's and the verifier's input).
MAX_POINT_DATA_CHARS = 80 + 400 + 5 * 12 + 120
ALL_KINDS = frozenset(k.value for k in ResearchKind)
FINDINGS_HEADER = "Findings (from what you gave me; nothing was looked up):"
WEB_FINDINGS_HEADER = (
    "Findings (from what you gave me and the pages you approved; what a site "
    "says is marked as the site's):"
)
PAGES_OFFER = (
    "To answer this well I'd like to read {n} web page{s}. Nothing is read "
    "until you approve the card in Approvals with your passkey:"
)
OPTIONS_HEADER = "Options:"
DRAFTS_HEADER = "Drafts (kept under Drafts; nothing is posted or sent):"
BOARD_HEADER = "The Board's view (three fixed members; you decide):"
STANCE_LABEL = {Stance.PRO: "For", Stance.CON: "Against"}
# ADR 0043 decided question 3: the four labels the owner sees.
COST_LABEL = {
    CostLevel.FREE: "Free",
    CostLevel.METERED: "Free up to a limit",
    CostLevel.PAID: "Costs money",
    CostLevel.UNKNOWN: "Unknown",
}
BOARD_STANCE = {board.Stance.FOR: "For", board.Stance.AGAINST: "Against"}
DRAFT_LABEL = {
    "post": "Post",
    "email": "Email",
    "article": "Article",
    "page_copy": "Page copy",
    "outline": "Outline",
}
HELD_BACK = "{n} {what} outside what you asked for {were} held back and not shown."
COSTS_HELD = "{n} cost {what} with no source {were} held back and not shown."
QUESTIONS_ONLY = "Before going further, the department needs answers from you."
BOARD_BRIEF = "The owner asked the Board for a judgment call on these options."
BUSINESS_NO_USABLE_RESULT = (
    "The Business CEO couldn't get a usable answer for this task. "
    "Try adding detail and posting again."
)
BUSINESS_NOT_ACCEPTED = (
    "The Business CEO didn't accept the result, so nothing is shown. "
    "Try adding detail and posting again."
)
BOARD_NO_RESEARCH = (
    "The Board has nothing to look at yet. Ask for your options to be laid "
    "out first, then ask the board."
)
BOARD_TOO_FEW_OPTIONS = (
    "The Board needs at least two options to weigh. Ask for the options to "
    "be laid out first, then ask the board."
)
BOARD_NO_BUDGET = (
    "The Board didn't start: the model budget left today doesn't cover its "
    "six calls. You can see spend in Settings."
)
BOARD_NO_TIME = (
    "The Board didn't start: this run doesn't have enough time left for its "
    "two rounds. Ask the board again."
)
# The most a Board pass can take: six member calls in two rounds, the
# verifier and the review, each well under a minute in practice; a pass
# that can't finish before the run's deadline doesn't start (#193).
BOARD_MIN_TIME = timedelta(minutes=6)
BOARD_NOT_VERIFIED = (
    "The Board's points didn't pass verification, so nothing is shown. "
    "You can ask the board again."
)
BOARD_NOT_ACCEPTED = (
    "The Business CEO didn't accept the Board's view, so nothing is shown. "
    "You can ask the board again."
)
# Stops that hold for the whole turn: once one step hits the kill switch or
# the day's budget, the later steps don't start and the note is left once
# (#340).
TURN_STOPS = frozenset({PAUSED_MID_RUN, BUDGET_REACHED})
# BOARD_NO_BUDGET is not a turn stop on purpose: the Board needs room for
# six calls, and what is left may still cover a question. If the question
# then finds the budget empty too, the owner already has a budget note, so
# its own budget stop is recorded without a second note (#340 review).
BUDGET_NOTES = frozenset({BUDGET_REACHED, BOARD_NO_BUDGET})
_NOTES = {
    NO_USABLE_RESULT: BUSINESS_NO_USABLE_RESULT,
    NOT_ACCEPTED: BUSINESS_NOT_ACCEPTED,
}


def scope_kinds(task: Task) -> frozenset[str]:
    """The task's fixed business kinds. Only a task with no kinds at all
    (made by hand) allows every kind; kinds of another CEO allow nothing."""
    if not task.scope_kinds:
        return ALL_KINDS
    return frozenset(task.scope_kinds) & ALL_KINDS


def claim_kinds(kinds: frozenset[str]) -> frozenset[str]:
    """The claim kinds a task's scope kinds allow (checked again at L0)."""
    allowed: set[str] = set()
    if ResearchKind.FINDING.value in kinds:
        allowed.add("finding")
    if ResearchKind.OPTION.value in kinds:
        allowed |= {f"option_{s.value}" for s in Stance}
        allowed |= {"option_cost", "option_free"}
    if ResearchKind.DRAFT.value in kinds:
        allowed |= {"draft_fact", "draft_cost"}
    return frozenset(allowed)


def _numbered(claims: list[Claim]) -> list[Claim]:
    return [replace(c, ref=f"I{i + 1}") for i, c in enumerate(claims)]


def _held_line(n: int) -> str:
    return HELD_BACK.format(
        n=n, what="entry" if n == 1 else "entries", were="was" if n == 1 else "were"
    )


def revision_note(kinds: frozenset[str]) -> str:
    """Why everything was held back, for the department's one revision."""
    allowed = " and ".join(sorted(kinds)) or "nothing this department makes"
    return (
        "Everything you produced was outside the task's scope. This task asks "
        f"only for {allowed}. Produce only that, or ask the owner a question."
    )


# --- Strategy & Research ------------------------------------------------------


def claims_of(result: ResearchResult) -> list[Claim]:
    """Findings, then every option point, as claims ``I1``, ``I2``... Each
    point is a claim on its own: it must be grounded in what it cites."""
    claims = [
        Claim(ref="", kind="finding", text=f.text, sources=f.sources)
        for f in result.findings
    ]
    for o in result.options:
        claims += _option_claims(o)
    return _numbered(claims)


def shown_label(cost: OptionCost | None) -> str | None:
    """The cost label the owner sees, or None for a result from before
    costs. The level is the model's word, so it is shown only when it
    travels with cited cost text in one checked claim
    (:func:`cost_claim_text`); otherwise it shows as Unknown (rule 6).
    Uncited text never gets here: the parser holds it back."""
    if cost is None:
        return None
    return COST_LABEL[cost.level if cost.text else CostLevel.UNKNOWN]


def cost_claim_text(name: str, cost: OptionCost) -> str:
    """The claim the desk checks for a cost: the label and the text
    together, so "Free" next to "costs $50 a day" fails L2."""
    return f"{name}: {COST_LABEL[cost.level]}. {cost.text}"


def _option_claims(o: Option) -> list[Claim]:
    """An option's points, then its cost text and free way when present:
    each is a claim, grounded in what it cites (ADR 0043 D3). Same order
    as :func:`render_result`."""
    claims = [
        Claim(
            ref="",
            kind=f"option_{p.stance.value}",
            text=f"{o.name}: {p.text}",
            sources=p.sources,
        )
        for p in o.points
    ]
    if o.cost is not None and o.cost.text:
        claims.append(
            Claim(
                ref="",
                kind="option_cost",
                text=cost_claim_text(o.name, o.cost),
                sources=o.cost.sources,
            )
        )
    if o.free_alternative is not None:
        claims.append(
            Claim(
                ref="",
                kind="option_free",
                text=f"A free way instead of {o.name}: {o.free_alternative.text}",
                sources=o.free_alternative.sources,
            )
        )
    return claims


def check_scope(
    kinds: frozenset[str], result: ResearchResult
) -> tuple[ResearchResult, list[dict[str, object]]]:
    """Drop findings or options of a kind the task didn't ask for. Returns
    the kept result and one code-only record per dropped entry (1-based
    position over findings then options, kind, reason)."""
    blocked: list[dict[str, object]] = []
    findings, options = result.findings, result.options
    if ResearchKind.FINDING.value not in kinds:
        blocked += [
            {"item": i + 1, "kind": "finding", "reason": "kind_not_in_scope"}
            for i in range(len(findings))
        ]
        findings = ()
    if ResearchKind.OPTION.value not in kinds:
        start = len(result.findings)
        blocked += [
            {"item": start + i + 1, "kind": "option", "reason": "kind_not_in_scope"}
            for i in range(len(options))
        ]
        options = ()
    return replace(result, findings=findings, options=options), blocked


def render_result(result: ResearchResult, held_back: int = 0) -> str | None:
    """The verified findings and options as the owner sees them, built by
    code after L3, or None when there are none and nothing was held back.
    The claim refs (``I1``...) match the verification's claims, whose
    sources the app links."""
    lines: list[str] = []
    n = 0
    cited = {s for f in result.findings for s in f.sources} | {
        s for o in result.options for c in _option_claims(o) for s in c.sources
    }
    if result.findings:
        web = any(s.startswith("web:") for s in cited)
        lines.append(WEB_FINDINGS_HEADER if web else FINDINGS_HEADER)
        for f in result.findings:
            n += 1
            lines.append(f"- {f.text} [I{n}]")
    if result.options:
        if lines:
            lines.append("")
        lines.append(OPTIONS_HEADER)
        for o in result.options:
            shown = shown_label(o.cost)
            label = "" if shown is None else f" ({shown})"
            lines.append(f"- {o.name}{label}")
            for p in o.points:
                n += 1
                lines.append(f"  - {STANCE_LABEL[p.stance]}: {p.text} [I{n}]")
            if o.cost is not None and o.cost.text:
                n += 1
                lines.append(f"  - Cost: {o.cost.text} [I{n}]")
            if o.free_alternative is not None:
                n += 1
                lines.append(f"  - Free way: {o.free_alternative.text} [I{n}]")
    notes = [_held_line(held_back)] if held_back else []
    if result.costs_held:
        notes.append(_costs_held_line(result.costs_held))
    if notes:
        if lines:
            lines.append("")
        lines += notes
    return "\n".join(lines) if lines else None


def _costs_held_line(n: int) -> str:
    return COSTS_HELD.format(
        n=n, what="note" if n == 1 else "notes", were="was" if n == 1 else "were"
    )


def research_json(result: ResearchResult) -> str:
    """A checked research result as stored JSON (with source ids)."""
    return json.dumps(
        {
            "findings": [
                {"text": f.text, "sources": list(f.sources)} for f in result.findings
            ],
            "options": [
                {
                    "name": o.name,
                    "points": [
                        {
                            "stance": p.stance.value,
                            "text": p.text,
                            "sources": list(p.sources),
                        }
                        for p in o.points
                    ],
                    **_stored_cost(o),
                }
                for o in result.options
            ],
        },
        ensure_ascii=False,
    )


def _stored_cost(o: Option) -> dict[str, Any]:
    if o.cost is None:
        return {}
    free = o.free_alternative
    return {
        "cost": {
            "level": o.cost.level.value,
            "text": o.cost.text,
            "sources": list(o.cost.sources),
        },
        "free_alternative": None
        if free is None
        else {"text": free.text, "sources": list(free.sources)},
    }


def research_from_json(text: str) -> ResearchResult:
    """The stored research result (written by :func:`research_json`)."""
    data = json.loads(text)
    return ResearchResult(
        summary="",
        findings=tuple(
            Finding(text=f["text"], sources=tuple(f["sources"]))
            for f in data["findings"]
        ),
        options=tuple(
            Option(
                name=o["name"],
                points=tuple(
                    Point(
                        stance=Stance(p["stance"]),
                        text=p["text"],
                        sources=tuple(p["sources"]),
                    )
                    for p in o["points"]
                ),
                cost=None
                if o.get("cost") is None
                else OptionCost(
                    level=CostLevel(o["cost"]["level"]),
                    text=o["cost"]["text"],
                    sources=tuple(o["cost"]["sources"]),
                ),
                free_alternative=None
                if o.get("free_alternative") is None
                else FreeWay(
                    text=o["free_alternative"]["text"],
                    sources=tuple(o["free_alternative"]["sources"]),
                ),
            )
            for o in data["options"]
        ),
        questions=(),
    )


def _keep_research(run: _Run, result: ResearchResult, shown: Message | None) -> None:
    if not result.options:
        return  # nothing the Board could weigh
    row = BusinessResult(
        owner_id=run.owner_id,
        task_id=run.task_id,
        message_id=shown.id if shown is not None else None,
        kind="research",
        body=research_json(result),
    )
    run.db.add(row)
    run.db.flush()


def _research_details(result: ResearchResult) -> dict[str, Any]:
    return {
        "findings": len(result.findings),
        "options": len(result.options),
        "points": sum(len(o.points) for o in result.options),
        "questions_dropped": result.dropped_questions,
        "costs_held": result.costs_held,
    }


# --- Marketing & Content ------------------------------------------------------


def content_claims(result: ContentResult) -> list[Claim]:
    """Every fact of every draft, then its cost text when present (ADR
    0043 D3), as claims in order. Same order as :func:`render_drafts`."""
    claims: list[Claim] = []
    for d in result.drafts:
        claims += [
            Claim(ref="", kind="draft_fact", text=f.text, sources=f.sources)
            for f in d.facts
        ]
        if d.cost is not None and d.cost.text:
            claims.append(
                Claim(
                    ref="",
                    kind="draft_cost",
                    text=cost_claim_text(d.title, d.cost),
                    sources=d.cost.sources,
                )
            )
    return _numbered(claims)


def check_content_scope(
    kinds: frozenset[str], result: ContentResult
) -> tuple[ContentResult, list[dict[str, object]]]:
    """Drop every draft if the task didn't ask for drafts."""
    if ResearchKind.DRAFT.value in kinds:
        return result, []
    blocked: list[dict[str, object]] = [
        {"item": i + 1, "kind": "draft", "reason": "kind_not_in_scope"}
        for i in range(len(result.drafts))
    ]
    return replace(result, drafts=()), blocked


def render_drafts(result: ContentResult, held_back: int = 0) -> str | None:
    """The verified drafts as the owner sees them, built by code after L3.
    Each fact line carries its claim ref."""
    lines: list[str] = []
    n = 0
    if result.drafts:
        lines.append(DRAFTS_HEADER)
    for d in result.drafts:
        where = " · ".join(x for x in (d.audience, d.channel) if x)
        lines.append("")
        lines.append(
            f"{DRAFT_LABEL[d.kind.value]}: {d.title}" + (f" ({where})" if where else "")
        )
        lines += [f"  {line}" if line else "" for line in d.body.splitlines()]
        if d.facts:
            lines.append("  Facts in it:")
            for f in d.facts:
                n += 1
                lines.append(f"  - {f.text} [I{n}]")
        if d.cost is not None:
            cost = f"  Cost: {shown_label(d.cost)}"
            if d.cost.text:
                n += 1
                cost += f". {d.cost.text} [I{n}]"
            lines.append(cost)
    notes = [_held_line(held_back)] if held_back else []
    if result.costs_held:
        notes.append(_costs_held_line(result.costs_held))
    if notes:
        if lines:
            lines.append("")
        lines += notes
    return "\n".join(lines) if lines else None


def _keep_drafts(run: _Run, result: ContentResult, shown: Message | None) -> None:
    rows = [
        ContentDraft(
            owner_id=run.owner_id,
            task_id=run.task_id,
            message_id=shown.id if shown is not None else None,
            kind=d.kind.value,
            title=d.title,
            audience=d.audience,
            channel=d.channel,
            body=d.body,
        )
        for d in result.drafts
    ]
    if not rows:
        return
    run.db.add_all(rows)
    run.db.flush()
    audit.append(
        run.db,
        owner_id=run.owner_id,
        actor=SYSTEM_ACTOR,
        action="draft.created",
        target=run.target,
        details={"drafts": [Ref.of("draft", r.id) for r in rows]},
    )


def _content_details(result: ContentResult) -> dict[str, Any]:
    return {
        "drafts": len(result.drafts),
        "facts": sum(len(d.facts) for d in result.drafts),
        "questions_dropped": result.dropped_questions,
        "costs_held": result.costs_held,
    }


# --- department turns ---------------------------------------------------------


@dataclass(frozen=True)
class _Dept:
    """How one department's result is checked, rendered and kept."""

    run: Callable[..., Any]
    details: Callable[[Any], dict[str, Any]]
    scope: Callable[[frozenset[str], Any], tuple[Any, list[dict[str, object]]]]
    claims: Callable[[Any], list[Claim]]
    render: Callable[[Any, int], str | None]
    keep: Callable[[_Run, Any, Message | None], None]
    has_entries: Callable[[Any], bool]


DEPTS: dict[Department, _Dept] = {
    Department.STRATEGY_RESEARCH: _Dept(
        run=strategy_research.run,
        details=_research_details,
        scope=check_scope,
        claims=claims_of,
        render=render_result,
        keep=_keep_research,
        has_entries=lambda r: bool(r.findings or r.options),
    ),
    Department.MARKETING_CONTENT: _Dept(
        run=marketing_content.run,
        details=_content_details,
        scope=check_content_scope,
        claims=content_claims,
        render=render_drafts,
        keep=_keep_drafts,
        has_entries=lambda r: bool(r.drafts),
    ),
}


def _offer_pages(
    run: _Run,
    task: Task,
    result: Any,
    extra: dict[str, Any],
    verified: Verification | None = None,
) -> None:
    """Pages the department named become one ``web.fetch`` card, only when
    pages were allowed (no web text in the task yet, #68). Shown by code.
    ``verified``: the desk run of the result that named them; the card shows
    it (Phase 12 D4). None when the result wasn't verified (questions only)."""
    pages = getattr(result, "pages", ())
    if not pages or not extra.get("pages_allowed"):
        return
    card, urls, dropped = web_research.propose_pages(
        run.db,
        run.owner_id,
        task.id,
        pages,
        verification_id=verified.id if verified is not None else None,
    )
    run.record(
        web_research.DEPARTMENT_ACTOR,
        "web.pages_proposed",
        {
            "approval": Ref.of("approval", card.id) if card else None,
            "pages": len(urls),
            "dropped": dropped,
        },
    )
    if card is None:
        return
    n = len(urls)
    lines = [
        PAGES_OFFER.format(n=n, s="" if n == 1 else "s"),
        *(f"- {u}" for u in urls),
    ]
    run.add("assistant", "\n".join(lines))


def render_reply(reply: str, questions: Sequence[str]) -> str:
    """The CEO's reply and the department's questions, marked as not
    verified; posted apart from the verified result."""
    lines = [reply]
    if questions:
        lines += ["", QUESTIONS_HEADER]
        lines += [f"- {q}" for q in questions]
    lines += ["", REPLY_NOT_VERIFIED]
    return "\n".join(lines)


def work(run: _Run, task: Task, today: date, time_zone: str) -> None:
    """One Business CEO turn on ``task``. Stop notes name the Business CEO.

    A pass answers, in the order they arrived, the newest owner message the
    department hasn't answered yet and the newest "Ask the board" that
    hasn't started a Board (#192). So a question followed quickly by "Ask
    the board" gets both, and "Ask the board" followed by a question still
    runs the Board the reply promised. A request is answered at most once.
    """
    try:
        # Read before the thread: a message landing in between is in the
        # thread but not "seen", so a pause is refused (safe), never the reverse.
        seen = plan_cost.last_owner_message(run.db, task)
        thread = _thread(run.db, task)
        owner = [m for m in thread if m.role == "user"]
        if not owner:
            return
        asks = [m for m in owner if board.is_board_request(m.text)]
        others = [m for m in owner if not board.is_board_request(m.text)]
        # A confirmed plan (ADR 0043 D4) runs now, though its plan was
        # already recorded. It is taken only by a pass with a work step.
        confirmed = plan_cost.has_confirmed(run.db, run.owner_id, run.task_id)
        pending_board = asks[-1] if asks and not _answered(run, asks[-1]) else None
        # Pages read since the last answer are new material: research
        # resumes with them (ADR 0029).
        read = len(web_research.web_sources(run.db, run.owner_id, task.id))
        pending_work = (
            others[-1]
            if others and (confirmed or not _work_answered(run, others[-1], read))
            else None
        )
        resumed = take_resumed(run) if pending_work is not None else None
        steps: list[tuple[int, str]] = []
        if pending_work is not None:
            steps.append((owner.index(pending_work), "work"))
        if pending_board is not None:
            steps.append((owner.index(pending_board), "board"))
        # A Board asked after the work's question is part of the work's
        # estimate, and waits with it if the turn pauses (ADR 0043 D4).
        board_after = (
            pending_work is not None
            and pending_board is not None
            and owner.index(pending_board) > owner.index(pending_work)
        )
        stopped = paused = halted = budget_noted = False
        for _, step in sorted(steps):
            if halted:
                break
            # Each step stops on its own and the other request is still
            # answered in this pass, so a pending Board never fires later on
            # an unrelated message (review of #329). Its note is posted at
            # once, in order, so no later exit can lose it (review of #355).
            if step == "board" and paused:
                run.record(SYSTEM_ACTOR, "business.step_waiting", {"step": step})
                continue
            try:
                if step == "work":
                    _work(
                        run, task, today, time_zone, thread, seen, resumed, board_after
                    )
                elif pending_board is not None:
                    _board(
                        run,
                        task,
                        today,
                        time_zone,
                        thread,
                        pending_board,
                        None if resumed is None else resumed.board_usd,
                    )
            except _Stop as stop:
                paused = paused or isinstance(stop, _Paused)
                run.db.rollback()
                # A paused plan already left its note; a budget note is posted
                # once per turn (main).
                if not stop.posted and not (budget_noted and stop.note in BUDGET_NOTES):
                    run.add("system", _NOTES.get(stop.note, stop.note))
                budget_noted = budget_noted or stop.note in BUDGET_NOTES
                run.record(SYSTEM_ACTOR, "business.step_stopped", {"step": step})
                stopped = True
                halted = stop.note in TURN_STOPS
        if stopped:
            # The turn still ends as stopped: the run takes no further pass,
            # as for any stop. The notes are already in the thread.
            raise _Stop("", posted=True)
    except _Stop as stop:
        if stop.posted:
            raise
        raise _Stop(_NOTES.get(stop.note, stop.note)) from None


def _work_answered(run: _Run, message: ThreadMessage, web_pages: int) -> bool:
    """Whether a department turn already planned with ``message`` as the
    newest owner question and with at least ``web_pages`` read pages
    (recorded on ``agent.plan``, #192)."""
    seen = run.db.scalars(
        select(AuditLogEntry.details).where(
            AuditLogEntry.owner_id == run.owner_id,
            AuditLogEntry.target == run.target,
            AuditLogEntry.action == "agent.plan",
            AuditLogEntry.details["answers"].astext == message.source_id,
        )
    ).all()
    return any(int(d.get("web_pages") or 0) >= web_pages for d in seen)


def _work(
    run: _Run,
    task: Task,
    today: date,
    time_zone: str,
    thread: list[ThreadMessage],
    seen: uuid.UUID | None,
    resumed: plan_cost.Resumed | None = None,
    board_after: bool = False,
) -> None:
    """``seen``: the newest owner message, read before ``thread`` was."""
    name = assistant_name(run.db, run.owner_id)
    scope = task.scope or task.title
    if resumed is not None:
        plan = CeoPlan(department=resumed.department, brief=resumed.brief, reply="")
        within_confirmed(
            run,
            resumed,
            partial(_rounds, run, task, today, time_zone, thread, plan, name, scope),
        )
        return
    new_turn(run)
    # The task's read pages, by label and site only (#620): the plan knows
    # they are there. Their words go to Strategy & Research, not the CEO.
    pages = [
        (w.label, w.host)
        for w in web_research.web_sources(run.db, run.owner_id, task.id)
    ]
    plan = run.call(
        BUSINESS_CEO_ACTOR,
        partial(
            business_ceo.plan_task,
            run.gateway,
            owner_id=run.owner_id,
            assistant_name=name,
            scope=scope,
            thread=thread,
            pages=pages,
        ),
    )
    # The plan's reply is the CEO's own text, unchecked: marked as such.
    reply = run.checked(
        BUSINESS_CEO_ACTOR, plan.reply, BUSINESS_CHECKED, **BUSINESS_CHECK
    )
    estimate = (
        plan_cost.turn_estimate_usd(
            run.gateway,
            ceo=Ceo.BUSINESS,
            department=plan.department,
            scope=scope,
            brief=plan.brief,
            thread=thread,
            rounds=MAX_REVISIONS + 1,
            extra=_web_text(run, task, plan.department),
        )
        if plan.department in DEPTS
        else None
    )
    # The Board asked after this question runs on this turn's research: its
    # most is part of the amount (ADR 0043 D4).
    board_usd = (
        board_bound_usd(run.gateway, name, scope, thread)
        if estimate is not None and board_after
        else Decimal(0)
    )
    if estimate is not None:
        estimate += board_usd
    run.add(
        "assistant",
        f"{reply}\n\n{REPLY_NOT_VERIFIED}\n{budget_line(run, estimate)}",
    )
    owner_asks = [
        m for m in thread if m.role == "user" and not board.is_board_request(m.text)
    ]
    run.record(
        BUSINESS_CEO_ACTOR,
        "agent.plan",
        {
            "department": plan.department.value if plan.department else "none",
            "cost": plan.cost.value,
            "prompt": plan.prompt_ref,
            "model_request_id": ref(plan.request_id),
            # The owner message this turn answers, and how many read pages
            # it had (#192): ids and counts only.
            "answers": Ref(owner_asks[-1].source_id) if owner_asks else None,
            "web_pages": len(web_research.web_sources(run.db, run.owner_id, task.id)),
        },
    )
    if plan.department is None:
        return
    if estimate is not None:
        ask_first(run, plan.department, plan.brief, estimate, seen, board_usd)
    _rounds(run, task, today, time_zone, thread, plan, name, scope)


def _web_text(run: _Run, task: Task, department: Department | None) -> str:
    """The read pages Strategy & Research gets, for sizing the estimate."""
    if department is not Department.STRATEGY_RESEARCH:
        return ""
    web = web_research.web_sources(run.db, run.owner_id, task.id)
    return "".join(web_research.source_text(web).values())


def _rounds(
    run: _Run,
    task: Task,
    today: date,
    time_zone: str,
    thread: list[ThreadMessage],
    plan: CeoPlan,
    name: str,
    scope: str,
) -> None:
    """The department's rounds for a planned turn (see :func:`_work`)."""
    kinds = scope_kinds(task)  # fixed when the task started (#58, #132)
    if plan.department is None:
        return
    dept = DEPTS.get(plan.department)
    if dept is None:  # parse_plan already refuses another CEO's department
        raise _Stop(NO_USABLE_RESULT)

    spec = departments.spec(plan.department)
    extra: dict[str, Any] = {}
    web_texts: dict[str, str] = {}
    if plan.department is Department.STRATEGY_RESEARCH:
        # Slice 3b (ADR 0029): the task's read pages as web findings, and
        # pages may be named only while no web text is in the task.
        web = web_research.web_sources(run.db, run.owner_id, task.id)
        extra = {
            "web": web,
            "pages_allowed": not web_research.has_web_text(
                run.db, run.owner_id, task.id
            ),
        }
        web_texts = web_research.source_text(web)
    notes = ""
    for round_no in range(MAX_REVISIONS + 1):
        result = run.call(
            spec.actor,
            partial(
                dept.run,
                run.gateway,
                owner_id=run.owner_id,
                assistant_name=name,
                scope=scope,
                brief=plan.brief,
                thread=thread,
                today=today,
                time_zone=time_zone,
                notes=notes,
                **extra,
            ),
        )
        run.record(
            spec.actor,
            "agent.work",
            {
                "round": round_no,
                "prompt": result.prompt_ref,
                "model_request_id": ref(result.request_id),
                **dept.details(result),
                "questions": len(result.questions),
            },
        )
        result, blocked = dept.scope(kinds, result)
        held = len(blocked)
        if blocked:
            run.record(
                SYSTEM_ACTOR, "scope.blocked", {"round": round_no, "blocked": blocked}
            )
            if not (dept.has_entries(result) or result.questions):
                notes = plan_cost.cap_notes(revision_note(kinds))
                continue
        claims = dept.claims(result)
        if not dept.has_entries(result):
            # Only questions (and maybe held-back entries): nothing to verify
            # or review, so no verifier or CEO call (#174). Shown unverified.
            # A draft of pure copy has entries but no claims: it still goes
            # through the desk and L3 below before it is shown or stored.
            lines = [QUESTIONS_ONLY]
            if held:
                lines += ["", _held_line(held)]
            asks = run.checked_all(
                spec.actor, result.questions, BUSINESS_CHECKED, **BUSINESS_CHECK
            )
            run.add("assistant", render_reply("\n".join(lines), asks))
            _offer_pages(run, task, result, extra)
            run.db.commit()
            return
        checks = _verify(
            run,
            name,
            today,
            ZoneInfo(time_zone),
            thread,
            claims,
            claim_kinds(kinds),
            extra_sources=web_texts,
        )
        desk = report(STAKES, *checks)
        run.record(
            VERIFIER_ACTOR,
            "agent.verify",
            {
                "round": round_no,
                "levels": desk.as_record(),
                "confidence": desk.confidence.value,
            },
        )
        if not desk.passed:
            _store_round(run, desk, round_no, claims, SUBJECT)
            notes = plan_cost.cap_notes(
                "\n".join(n for c in checks for n in c.notes) or "Check the result."
            )
            continue
        review = run.call(
            spec.ceo_actor,
            partial(
                business_ceo.review_result,
                run.gateway,
                owner_id=run.owner_id,
                assistant_name=name,
                scope=scope,
                brief=plan.brief,
                thread=thread,
                result=result,
            ),
        )
        run.record(
            spec.ceo_actor,
            "agent.review",
            {
                "round": round_no,
                "level": "L3",
                "verdict": review.verdict.value,
                "prompt": review.prompt_ref,
                "model_request_id": ref(review.request_id),
            },
        )
        if review.verdict is Verdict.ACCEPT:
            reply = run.checked(
                BUSINESS_CEO_ACTOR, review.reply, BUSINESS_CHECKED, **BUSINESS_CHECK
            )
            questions = run.checked_all(
                spec.actor, result.questions, BUSINESS_CHECKED, **BUSINESS_CHECK
            )
            run.add("assistant", render_reply(reply, questions))
            body = dept.render(result, held)
            shown = run.add("assistant", body) if body is not None else None
            checked = verification.store(
                run.db,
                owner_id=run.owner_id,
                report=report(STAKES, *checks, Check(Level.L3, passed=True)),
                subject=SUBJECT,
                message_id=shown.id if shown is not None else None,
                task_id=run.task_id,
                round_no=round_no,
                actor=VERIFIER_ACTOR,
                claims=claims,
            )
            dept.keep(run, result, shown)
            _offer_pages(run, task, result, extra, checked)
            run.db.commit()
            return
        l3 = Check(Level.L3, passed=False, problems=(f"L3:{review.verdict.value}",))
        _store_round(run, report(STAKES, *checks, l3), round_no, claims, SUBJECT)
        if review.verdict is Verdict.REJECT:
            break
        notes = plan_cost.cap_notes(review.notes)
    raise _Stop(NOT_ACCEPTED)


# --- the Board ------------------------------------------------------------------


def board_input(
    scope: str, thread: Sequence[ThreadMessage], research: ResearchResult
) -> board.BoardInput:
    """What every member sees: the scope, the owner's thread and the
    research, its findings, points, costs and free ways tagged with their
    ``I`` refs, in :func:`claims_of` order."""
    claims = claims_of(research)
    by_ref = iter(claims)
    findings = [{"ref": next(by_ref).ref, "text": f.text} for f in research.findings]
    options: list[dict[str, object]] = []
    for o in research.options:
        entry: dict[str, object] = {
            "name": o.name,
            "points": [
                {"ref": next(by_ref).ref, "stance": p.stance.value, "text": p.text}
                for p in o.points
            ],
        }
        if o.cost is not None:
            entry["cost"] = shown_label(o.cost)
            if o.cost.text:
                entry["cost_text"] = {"ref": next(by_ref).ref, "text": o.cost.text}
        if o.free_alternative is not None:
            entry["free_way"] = {
                "ref": next(by_ref).ref,
                "text": o.free_alternative.text,
            }
        options.append(entry)
    data = {"findings": findings, "options": options}
    return board.BoardInput(
        scope=scope,
        thread=thread,
        options=tuple(o.name for o in research.options),
        claims={c.ref: c.sources for c in claims},
        data=json.dumps(data, ensure_ascii=False, indent=1),
    )


def board_claims(outcome: board.Outcome) -> list[Claim]:
    """Every final point of every member, as claims, in the shown order."""
    return _numbered(
        [
            Claim(
                ref="",
                kind=f"board_{p.stance.value}",
                text=f"{p.option}: {p.text}",
                sources=p.sources,
            )
            for v in outcome.views
            for p in v.points
        ]
    )


BOARD_CLAIM_KINDS = frozenset(f"board_{s.value}" for s in board.Stance)


def render_board(outcome: board.Outcome) -> str:
    """The Board's outcome as the owner sees it, built by code."""
    lines = [BOARD_HEADER, "", "Options: " + "; ".join(outcome.options)]
    if outcome.pick is not None:
        lines.append(
            f"Board's pick: {outcome.pick} ({outcome.votes[outcome.pick]} of 3)"
        )
    else:
        lines.append("No pick: the board is split.")
    dissents = {v.member for v in outcome.dissents} if outcome.pick else set()
    n = 0
    for v in outcome.views:
        mark = " (dissent)" if v.member in dissents else ""
        lines.append("")
        lines.append(f"{v.member.label} picked {v.pick or 'none of them'}{mark}")
        for p in v.points:
            n += 1
            lines.append(f"  - {BOARD_STANCE[p.stance]} {p.option}: {p.text} [I{n}]")
    return "\n".join(lines)


def _code(options: Sequence[str], pick: str | None) -> str:
    """An option as an audit code (1-based position), never its name."""
    return str(options.index(pick) + 1) if pick is not None else "none"


def latest_research(run: _Run) -> BusinessResult | None:
    """The task's latest accepted research result."""
    return run.db.scalar(
        select(BusinessResult)
        .where(
            BusinessResult.owner_id == run.owner_id,
            BusinessResult.task_id == run.task_id,
            BusinessResult.kind == "research",
        )
        .order_by(BusinessResult.created_at.desc(), BusinessResult.id.desc())
        .limit(1)
    )


def _answered(run: _Run, request: ThreadMessage) -> bool:
    """Whether this "Ask the board" message already started (or was refused)
    a Board: one request runs at most one Board, even when a later pass of
    the same run sees it again as the newest message (coordinator review)."""
    found = run.db.scalar(
        select(AuditLogEntry.id)
        .where(
            AuditLogEntry.owner_id == run.owner_id,
            AuditLogEntry.target == run.target,
            AuditLogEntry.action.in_(("board.start", "board.refused")),
            AuditLogEntry.details["request"].astext == request.source_id,
        )
        .limit(1)
    )
    return found is not None


def _followup_texts(
    name: str, seat: board.BoardInput, thread: Sequence[ThreadMessage]
) -> tuple[str, str]:
    """The largest inputs the verifier and the CEO review can get after the
    Board: the thread plus every final point at its maximum size (three
    seats, six points each), for sizing the envelope."""
    points = 3 * board.MAX_POINTS
    point = MAX_POINT_DATA_CHARS
    thread_text = threads_render(thread)
    # 4 bytes a character: the estimate counts bytes (review of #322).
    pad = board.WORST_CHAR
    verifier = prompts.load("verifier").text + thread_text + pad * (points * point)
    review = (
        prompts.load(business_ceo.REVIEW_PROMPT).render(assistant_name=name)
        + seat.scope
        + BOARD_BRIEF
        + thread_text
        + pad * (points * point + 2000)
    )
    return verifier, review


def board_envelope_usd(
    gateway: Gateway[Any],
    name: str,
    seat: board.BoardInput,
    thread: Sequence[ThreadMessage],
) -> Decimal:
    """Six member calls, the verifier and the CEO review, each at its role's
    worst case for the largest input it can get."""
    verifier, review = _followup_texts(name, seat, thread)
    return (
        gateway.worst_case_usd(Role.BOARD, board.input_text(seat, name)) * board.CALLS
        + gateway.worst_case_usd(Role.VERIFIER, verifier)
        + gateway.worst_case_usd(Role.CEO, review)
    )


def board_bound_usd(
    gateway: Gateway[Any],
    name: str,
    scope: str,
    thread: Sequence[ThreadMessage],
) -> Decimal:
    """The most a Board after this turn can cost, before its research
    exists (ADR 0043 D4): its envelope for the largest research the
    department can return (every option name at full length, the data at
    the department's output cap), on a thread that also has this turn's
    plan reply and result at their caps."""
    per_token = plan_cost.BYTES_PER_OUTPUT_TOKEN
    worst = board.WORST_CHAR  # 4 bytes: the estimate counts bytes
    research = gateway.output_cap(Role.DEPARTMENT) * per_token
    added = gateway.output_cap(Role.CEO) * per_token + research
    longest = worst * strategy_research.MAX_OPTION_NAME_CHARS
    seat = board.BoardInput(
        scope=scope,
        thread=[
            *thread,
            ThreadMessage(
                role="assistant",
                text=worst * (added // len(worst.encode()) + 1),
                source_id="message:bound",
            ),
        ],
        options=tuple(f"{longest}{i}" for i in range(strategy_research.MAX_OPTIONS)),
        claims={},
        data=worst * (research // len(worst.encode()) + 1),
    )
    return board_envelope_usd(gateway, name, seat, seat.thread)


def _board(
    run: _Run,
    task: Task,
    today: date,
    time_zone: str,
    thread: list[ThreadMessage],
    request: ThreadMessage,
    confirmed_usd: Decimal | None = None,
) -> None:
    """``confirmed_usd``: on a confirmed turn, the Board's share of the
    confirmed amount (ADR 0043 D4); a Board needing more is refused, the
    amount is never raised."""
    if _answered(run, request):
        return
    # The kill switch is checked before anything else: a paused turn leaves
    # no Board trace at all, not even a refusal or a budget hold (#340).
    run.gate_open(BOARD_ACTOR)
    asked = {"request": Ref(request.source_id)}
    name = assistant_name(run.db, run.owner_id)
    stored = latest_research(run)
    if stored is None:
        run.record(SYSTEM_ACTOR, "board.refused", {**asked, "reason": "no_research"})
        raise _Stop(BOARD_NO_RESEARCH)
    research = research_from_json(stored.body)
    if len(research.options) < 2:
        run.record(
            SYSTEM_ACTOR, "board.refused", {**asked, "reason": "too_few_options"}
        )
        raise _Stop(BOARD_TOO_FEW_OPTIONS)
    left = run.time_left()
    if left is not None and left < BOARD_MIN_TIME:
        # A research pass and a Board pass in one run share its deadline.
        run.record(SYSTEM_ACTOR, "board.refused", {**asked, "reason": "no_time"})
        raise _Stop(BOARD_NO_TIME)
    seat = board_input(task.scope or task.title, thread, research)
    need = board_envelope_usd(run.gateway, name, seat, thread)
    if confirmed_usd is not None and need > confirmed_usd:
        run.record(SYSTEM_ACTOR, "board.refused", {**asked, "reason": "budget"})
        raise _Stop(BOARD_NO_BUDGET)
    run.db.commit()  # no transaction open while the envelope is held
    try:
        envelope = anyio.from_thread.run(
            partial(run.gateway.hold_budget, run.owner_id, Role.BOARD, need)
        )
    except BudgetExceededError:
        run.record(SYSTEM_ACTOR, "board.refused", {**asked, "reason": "budget"})
        raise _Stop(BOARD_NO_BUDGET) from None
    try:
        run.record(
            SYSTEM_ACTOR,
            "board.start",
            {
                **asked,
                "research": Ref.of("business_result", stored.id),
                "options": len(seat.options),
            },
        )
        _board_rounds(run, name, today, time_zone, thread, seat, envelope)
    finally:
        # Whatever the Board didn't draw goes back, on every way out.
        anyio.from_thread.run(run.gateway.release_budget, envelope)


def _board_rounds(
    run: _Run,
    name: str,
    today: date,
    time_zone: str,
    thread: list[ThreadMessage],
    seat: board.BoardInput,
    envelope: Any,
) -> None:
    def ask(
        member: board.Member, round_no: int, others: Sequence[board.View]
    ) -> board.View:
        v = run.call(
            BOARD_ACTOR,
            partial(
                board.view,
                run.gateway,
                owner_id=run.owner_id,
                assistant_name=name,
                member=member,
                round_no=round_no,
                board=seat,
                others=others,
                budget=envelope,
            ),
        )
        run.record(
            BOARD_ACTOR,
            "board.view",
            {
                "member": member.value,
                "round": round_no,
                "pick": _code(seat.options, v.pick),
                "points": len(v.points),
                "prompt": v.prompt_ref,
                "model_request_id": ref(v.request_id),
            },
        )
        return v

    first = [ask(m, 1, ()) for m in board.Member]
    final = [
        ask(v.member, 2, [o for o in first if o.member is not v.member]) for v in first
    ]
    outcome = board.tally(seat.options, final)
    run.record(
        SYSTEM_ACTOR,
        "board.outcome",
        {
            "pick": _code(seat.options, outcome.pick) if outcome.pick else "split",
            "votes": {_code(seat.options, o): n for o, n in outcome.votes.items()},
            # Same as the rendered message: dissents exist only against a pick.
            "dissents": [v.member.value for v in outcome.dissents]
            if outcome.pick
            else [],
        },
    )
    claims = board_claims(outcome)
    checks = _verify(
        run,
        name,
        today,
        ZoneInfo(time_zone),
        thread,
        claims,
        BOARD_CLAIM_KINDS,
        budget=envelope,
    )
    desk = report(STAKES, *checks)
    run.record(
        VERIFIER_ACTOR,
        "agent.verify",
        {"round": 0, "levels": desk.as_record(), "confidence": desk.confidence.value},
    )
    if not desk.passed:
        _store_round(run, desk, 0, claims, BOARD_SUBJECT)
        raise _Stop(BOARD_NOT_VERIFIED)
    review = run.call(
        BUSINESS_CEO_ACTOR,
        partial(
            business_ceo.review_result,
            run.gateway,
            owner_id=run.owner_id,
            assistant_name=name,
            scope=seat.scope,
            brief=BOARD_BRIEF,
            thread=thread,
            result=outcome,
            budget=envelope,
        ),
    )
    run.record(
        BUSINESS_CEO_ACTOR,
        "agent.review",
        {
            "round": 0,
            "level": "L3",
            "subject": "board",
            "verdict": review.verdict.value,
            "prompt": review.prompt_ref,
            "model_request_id": ref(review.request_id),
        },
    )
    if review.verdict is not Verdict.ACCEPT:
        l3 = Check(Level.L3, passed=False, problems=(f"L3:{review.verdict.value}",))
        _store_round(run, report(STAKES, *checks, l3), 0, claims, BOARD_SUBJECT)
        raise _Stop(BOARD_NOT_ACCEPTED)
    reply = run.checked(
        BUSINESS_CEO_ACTOR, review.reply, BUSINESS_CHECKED, **BUSINESS_CHECK
    )
    run.add("assistant", render_reply(reply, ()))
    shown = run.add("assistant", render_board(outcome))
    verification.store(
        run.db,
        owner_id=run.owner_id,
        report=report(STAKES, *checks, Check(Level.L3, passed=True)),
        subject=BOARD_SUBJECT,
        message_id=shown.id,
        task_id=run.task_id,
        round_no=0,
        actor=VERIFIER_ACTOR,
        claims=claims,
    )
    run.db.commit()


def _verify(
    run: _Run,
    name: str,
    today: date,
    zone: ZoneInfo,
    thread: Sequence[ThreadMessage],
    claims: Sequence[Claim],
    allowed_kinds: frozenset[str],
    budget: Any = None,
    extra_sources: Mapping[str, str] | None = None,
) -> list[Check]:
    """L0, L1 and, if they pass, L2 for one result's claims. L0 checks the
    claim kinds again, behind the scope guard. ``extra_sources`` are web
    pages' quoted words (untrusted, shown in the verifier's untrusted
    block)."""
    texts = {**verification.source_text(thread), **(extra_sources or {})}
    grounding = l1(claims, texts, today=today, owner_zone=zone)
    checks = [
        l0(
            claims,
            owns=verification.owner_sources(run.db, run.owner_id),
            today=today,
            allowed_kinds=allowed_kinds,
        ),
        grounding,
    ]
    if all(c.passed for c in checks):
        checks.append(
            run.call(
                VERIFIER_ACTOR,
                partial(
                    verify,
                    run.gateway,
                    owner_id=run.owner_id,
                    assistant_name=name,
                    stakes=STAKES,
                    today=today,
                    claims=claims,
                    source_text=texts,
                    flagged={code.partition(":")[0] for code in grounding.flags},
                    owner_zone=zone,
                    budget=budget,
                ),
            )
        )
    return checks
