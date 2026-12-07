"""The Engineering department's turn on a task (Phase 7, #210, #211, #212).

A task the router handed to Engineering (``tasks.ceo = 'engineering'``) is
worked here. Everything around the work is shared with
:mod:`jarvis_core.personal`: the run row, heartbeat, pass limit, deadline,
the kill-switch gate check before every model call, and no transaction
open during a model call.

1. The department drafts one item from the owner's request (no plan step:
   Engineering reports to Jarvis, not to a CEO). Only questions: they are
   shown unverified, with no verifier or review call.
2. Verification desk on the problem and every acceptance criterion, with
   the **high-stakes** verifier (the item becomes an approval proposal in
   slice 2; owner decision 6). A failure goes back once as notes.
3. L3: the engineering review (CEO role, its own prompt).
4. On accept, **code** decides whether the item is owner-only (a protected
   path or its name anywhere in the request or the item, CLAUDE.md rule 11)
   and builds the ready-to-run prompt from the fixed header and footer, or
   none for an owner-only item. The item is stored sealed; the thread gets
   a code-rendered summary that carries the verification.

Nothing is sent anywhere: filing the issue is slice 2, through a signed
approval and the executor. Audit entries hold ids, counts and codes only.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from jarvis_verify import Check, Claim, Level, l0, l1, report, verify
from jarvis_verify.desk import stakes_for

from jarvis_agents import engineering as eng
from jarvis_agents.personal_ceo import Verdict
from jarvis_agents.thread import ThreadMessage
from jarvis_core import audit, verification
from jarvis_core.audit import ref
from jarvis_core.db.models import EngineeringItem, Message, Task
from jarvis_core.orchestrator import assistant_name
from jarvis_core.personal import (
    MAX_REVISIONS,
    NO_USABLE_RESULT,
    NOT_ACCEPTED,
    QUESTIONS_HEADER,
    REPLY_NOT_VERIFIED,
    SYSTEM_ACTOR,
    VERIFIER_ACTOR,
    _Run,
    _Stop,
    _store_round,
    _thread,
)
from jarvis_guardian.dlp import Ref

ACTOR = "agent:engineering"
SUBJECT = "engineering_item"
# Every item becomes an approval proposal (slice 2): high-stakes verifier.
STAKES = stakes_for(becomes_approval=True)
CLAIM_KINDS = frozenset({"requirement"})
# Engineering replies describe this app's features ("the calendar sync
# bug"), so only sending and posting are checked (#327, #339).
ENGINEERING_CHECKED = ("email_send", "messages", "posts")
ENGINEERING_CHECK: dict[str, Any] = {"strict": ("messages",)}
ITEM_HEADER = "Engineering item (a draft; nothing is filed or changed):"
PROMPT_READY = "The Claude Code prompt is ready to copy under More > Engineering."
OWNER_ONLY_NOTE = (
    "This touches a protected part of the assistant ({hits}). It is marked "
    "for your own review, and no ready-to-run prompt is made for it."
)
QUESTIONS_ONLY = "Before drafting this, the Engineering department needs answers."
REFUSED_NOTE = (
    "Code refused your answer because it had: {codes}. Everything you write is "
    "quoted into a prompt a developer runs, so write plain descriptions only: no "
    "commands, code, pipes, links, secrets, or anything about merging, "
    "branches, skipping checks or changing rules."
)
ENGINEERING_NO_USABLE_RESULT = (
    "The Engineering department couldn't get a usable answer for this task. "
    "Try adding detail and posting again."
)
ENGINEERING_NOT_ACCEPTED = (
    "The engineering review didn't accept the draft, so nothing is shown. "
    "Try adding detail and posting again."
)
_NOTES = {
    NO_USABLE_RESULT: ENGINEERING_NO_USABLE_RESULT,
    NOT_ACCEPTED: ENGINEERING_NOT_ACCEPTED,
}


def claims_of(item: eng.Item) -> list[Claim]:
    """The problem, each acceptance criterion, then the notes for the
    implementer, as claims ``I1``... All of them reach the prompt, so all of
    them must be grounded in what the owner wrote (review finding M1)."""
    parts = [item.problem, *item.acceptance, item.prompt_body]
    return [
        Claim(ref=f"I{i + 1}", kind="requirement", text=p.text, sources=p.sources)
        for i, p in enumerate(parts)
    ]


def render_item(item: eng.Item, hits: Sequence[str]) -> str:
    """What the thread shows: the item with claim refs, and whether a
    prompt was made. Built by code after L3."""
    lines = [
        ITEM_HEADER,
        "",
        f"{'Fix' if item.kind is eng.ItemKind.FIX else 'Feature'}: {item.title}",
        f"Problem: {item.problem.text} [I1]",
        "Acceptance criteria:",
        *(f"- {a.text} [I{i + 2}]" for i, a in enumerate(item.acceptance)),
    ]
    if item.areas:
        lines.append("Areas: " + ", ".join(item.areas))
    n = len(item.acceptance) + 2
    lines.append(f"Notes for the implementer: {item.prompt_body.text} [I{n}]")
    lines.append("")
    lines.append(OWNER_ONLY_NOTE.format(hits=", ".join(hits)) if hits else PROMPT_READY)
    return "\n".join(lines)


def render_reply(reply: str, questions: Sequence[str]) -> str:
    """The review's reply and the department's questions, marked unverified."""
    lines = [reply]
    if questions:
        lines += ["", QUESTIONS_HEADER, *(f"- {q}" for q in questions)]
    lines += ["", REPLY_NOT_VERIFIED]
    return "\n".join(lines)


def work(run: _Run, task: Task, today: date, time_zone: str) -> None:
    """One Engineering turn on ``task``. Stop notes name the department."""
    try:
        _work(run, task, today, time_zone)
    except _Stop as stop:
        raise _Stop(_NOTES.get(stop.note, stop.note)) from None


def _work(run: _Run, task: Task, today: date, time_zone: str) -> None:
    name = assistant_name(run.db, run.owner_id)
    scope = task.scope or task.title
    thread = _thread(run.db, task)
    request = [m.text for m in thread if m.role == "user"]
    if not request:
        return
    notes = ""
    refused = False
    for round_no in range(MAX_REVISIONS + 1):
        result = run.call(
            ACTOR,
            partial(
                eng.run,
                run.gateway,
                owner_id=run.owner_id,
                assistant_name=name,
                scope=scope,
                thread=thread,
                today=today,
                notes=notes,
            ),
        )
        run.record(
            ACTOR,
            "agent.work",
            {
                "round": round_no,
                "prompt": result.prompt_ref,
                "model_request_id": ref(result.request_id),
                "items": len(result.items),
                "questions": len(result.questions),
            },
        )
        refused = bool(result.refused)
        if refused:
            # Content code won't put into a prompt: one revision, with the
            # codes (never the text) as notes and in the audit log.
            run.record(
                SYSTEM_ACTOR,
                "engineering.refused",
                {"round": round_no, "codes": list(result.refused)},
            )
            notes = REFUSED_NOTE.format(codes=", ".join(result.refused))
            continue
        if not result.items:
            # Only questions: nothing to verify or review.
            questions = run.checked_all(
                ACTOR, result.questions, ENGINEERING_CHECKED, **ENGINEERING_CHECK
            )
            run.add("assistant", render_reply(QUESTIONS_ONLY, questions))
            run.db.commit()
            return
        item = result.items[0]
        claims = claims_of(item)
        checks = _verify(run, name, today, ZoneInfo(time_zone), thread, claims)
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
            notes = "\n".join(n for c in checks for n in c.notes) or "Check the item."
            continue
        review = run.call(
            eng.REVIEW_ACTOR,
            partial(
                eng.review_result,
                run.gateway,
                owner_id=run.owner_id,
                assistant_name=name,
                scope=scope,
                thread=thread,
                result=result,
            ),
        )
        run.record(
            eng.REVIEW_ACTOR,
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
            _keep(
                run,
                item,
                request,
                review.reply,
                result.questions,
                checks,
                claims,
                round_no,
            )
            return
        l3 = Check(Level.L3, passed=False, problems=(f"L3:{review.verdict.value}",))
        _store_round(run, report(STAKES, *checks, l3), round_no, claims, SUBJECT)
        if review.verdict is Verdict.REJECT:
            break
        notes = review.notes
    raise _Stop(NO_USABLE_RESULT if refused else NOT_ACCEPTED)


def _keep(
    run: _Run,
    item: eng.Item,
    request: Sequence[str],
    reply: str,
    questions: Sequence[str],
    checks: Sequence[Check],
    claims: Sequence[Claim],
    round_no: int,
) -> None:
    hits = eng.owner_only(item, request)  # decided by code (rule 11)
    prompt = None if hits else eng.ready_prompt(item)
    labels = [item.kind.value, *([eng.OWNER_ONLY_LABEL] if hits else [])]
    reply = run.checked(
        eng.REVIEW_ACTOR, reply, ENGINEERING_CHECKED, **ENGINEERING_CHECK
    )
    questions = run.checked_all(
        ACTOR, questions, ENGINEERING_CHECKED, **ENGINEERING_CHECK
    )
    run.add("assistant", render_reply(reply, questions))
    shown: Message = run.add("assistant", render_item(item, hits))
    verification.store(
        run.db,
        owner_id=run.owner_id,
        report=report(STAKES, *checks, Check(Level.L3, passed=True)),
        subject=SUBJECT,
        message_id=shown.id,
        task_id=run.task_id,
        round_no=round_no,
        actor=VERIFIER_ACTOR,
        claims=claims,
    )
    row = EngineeringItem(
        owner_id=run.owner_id,
        task_id=run.task_id,
        message_id=shown.id,
        kind=item.kind.value,
        title=item.title,
        issue_body=eng.issue_body(item),
        prompt=prompt,
        owner_only=bool(hits),
        labels=labels,
    )
    run.db.add(row)
    run.db.flush()
    audit.append(
        run.db,
        owner_id=run.owner_id,
        actor=SYSTEM_ACTOR,
        action="engineering.item_created",
        target=run.target,
        details={
            "item": Ref.of("engineering_item", row.id),
            "owner_only": bool(hits),
            # Codes from the fixed protected list, never request text.
            "protected": list(hits),
        },
    )
    run.db.commit()


def _verify(
    run: _Run,
    name: str,
    today: date,
    zone: ZoneInfo,
    thread: Sequence[ThreadMessage],
    claims: Sequence[Claim],
) -> list[Check]:
    """L0 (owned sources, requirement claims only), L1 and, if they pass, L2
    with the high-stakes verifier."""
    texts = verification.source_text(thread)
    grounding = l1(claims, texts, today=today, owner_zone=zone)
    checks: list[Any] = [
        l0(
            claims,
            owns=verification.owner_sources(run.db, run.owner_id),
            today=today,
            allowed_kinds=CLAIM_KINDS,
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
                ),
            )
        )
    return checks
