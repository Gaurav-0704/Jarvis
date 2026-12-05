"""The Business CEO's turn on a task (#133, #134): plan, research, L3 review.

A task the router handed to the Business CEO (``tasks.ceo = 'business'``)
is worked here instead of by the Personal CEO. Everything around the work
is shared with :mod:`jarvis_core.personal`: the run row, heartbeat, pass
limit, deadline, kill-switch gate check before every model call, and no
transaction open during a model call. Only the steps differ:

1. The Business CEO plans (gate check ``agent:business_ceo``). It answers
   itself or activates Strategy & Research on demand.
2. Strategy & Research works the brief from the thread only (no tools, no
   web; ``agent:strategy_research``).
3. Scope guard: findings or options of a kind the task didn't ask for are
   held back (not shown), audited as ``scope.blocked`` with codes only, and
   counted in the owner's reply. They aren't records, so there is nothing
   to store or release; if nothing is left, the department is told why once.
4. Verification desk: L0 and L1 in code, then L2 (routine stakes), on every
   finding and every option point as its own claim. A failure goes back as
   revision notes (one revision at most, as for personal tasks).
5. The Business CEO reviews (L3). On accept, code renders the result; only
   that message carries the verification.

Nothing is stored but messages, audit entries and the verification record:
findings are research for the owner to read, not suggestions to accept.
Every audit entry holds ids, counts, verdicts and prompt versions only.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import date
from functools import partial
from zoneinfo import ZoneInfo

from jarvis_verify import Check, Claim, Level, l0, l1, report, verify

from jarvis_agents import business_ceo, departments, strategy_research
from jarvis_agents.departments import BUSINESS_CEO_ACTOR, Department
from jarvis_agents.personal_ceo import Verdict
from jarvis_agents.strategy_research import ResearchKind, ResearchResult, Stance
from jarvis_agents.thread import ThreadMessage
from jarvis_core import verification
from jarvis_core.audit import ref
from jarvis_core.db.models import Task
from jarvis_core.orchestrator import assistant_name
from jarvis_core.personal import (
    MAX_REVISIONS,
    NO_USABLE_RESULT,
    NOT_ACCEPTED,
    QUESTIONS_HEADER,
    REPLY_NOT_VERIFIED,
    STAKES,
    SYSTEM_ACTOR,
    VERIFIER_ACTOR,
    _Run,
    _Stop,
    _store_round,
    _thread,
)

SUBJECT = "business_result"
ALL_KINDS = frozenset(k.value for k in ResearchKind)
FINDINGS_HEADER = "Findings (from what you gave me; nothing was looked up):"
OPTIONS_HEADER = "Options:"
STANCE_LABEL = {Stance.PRO: "For", Stance.CON: "Against"}
HELD_BACK = "{n} {what} outside what you asked for {were} held back and not shown."
BUSINESS_NO_USABLE_RESULT = (
    "The Business CEO couldn't get a usable answer for this task. "
    "Try adding detail and posting again."
)
BUSINESS_NOT_ACCEPTED = (
    "The Business CEO didn't accept the result, so nothing is shown. "
    "Try adding detail and posting again."
)
_NOTES = {
    NO_USABLE_RESULT: BUSINESS_NO_USABLE_RESULT,
    NOT_ACCEPTED: BUSINESS_NOT_ACCEPTED,
}


def scope_kinds(task: Task) -> frozenset[str]:
    """The task's fixed business kinds. Only a task with no kinds at all
    (made by hand) allows both; kinds of another CEO allow nothing."""
    if not task.scope_kinds:
        return ALL_KINDS
    return frozenset(task.scope_kinds) & ALL_KINDS


def claims_of(result: ResearchResult) -> list[Claim]:
    """Findings, then every option point, as claims ``I1``, ``I2``... Each
    point is a claim on its own: it must be grounded in what it cites."""
    claims = [
        Claim(ref="", kind="finding", text=f.text, sources=f.sources)
        for f in result.findings
    ]
    claims += [
        Claim(
            ref="",
            kind=f"option_{p.stance.value}",
            text=f"{o.name}: {p.text}",
            sources=p.sources,
        )
        for o in result.options
        for p in o.points
    ]
    return [replace(c, ref=f"I{i + 1}") for i, c in enumerate(claims)]


def claim_kinds(kinds: frozenset[str]) -> frozenset[str]:
    """The claim kinds (:func:`claims_of`) a task's scope kinds allow."""
    allowed: set[str] = set()
    if ResearchKind.FINDING.value in kinds:
        allowed.add("finding")
    if ResearchKind.OPTION.value in kinds:
        allowed |= {f"option_{s.value}" for s in Stance}
    return frozenset(allowed)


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


def revision_note(kinds: frozenset[str]) -> str:
    """Why everything was held back, for the department's one revision."""
    allowed = " and ".join(sorted(kinds))
    return (
        "Everything you produced was outside the task's scope. This task asks "
        f"only for {allowed}. Produce only that, or ask the owner a question."
    )


def render_reply(reply: str, result: ResearchResult) -> str:
    """The CEO's reply and the department's questions, marked as not
    verified; posted apart from the verified findings."""
    lines = [reply]
    if result.questions:
        lines += ["", QUESTIONS_HEADER]
        lines += [f"- {q}" for q in result.questions]
    lines += ["", REPLY_NOT_VERIFIED]
    return "\n".join(lines)


def render_result(result: ResearchResult, held_back: int = 0) -> str | None:
    """The verified findings and options as the owner sees them, built by
    code after L3, or None when there are none and nothing was held back.
    The claim refs (``I1``...) match the verification's claims, whose
    sources the app links."""
    lines: list[str] = []
    n = 0
    if result.findings:
        lines.append(FINDINGS_HEADER)
        for f in result.findings:
            n += 1
            lines.append(f"- {f.text} [I{n}]")
    if result.options:
        if lines:
            lines.append("")
        lines.append(OPTIONS_HEADER)
        for o in result.options:
            lines.append(f"- {o.name}")
            for p in o.points:
                n += 1
                lines.append(f"  - {STANCE_LABEL[p.stance]}: {p.text} [I{n}]")
    if held_back:
        if lines:
            lines.append("")
        lines.append(
            HELD_BACK.format(
                n=held_back,
                what="entry" if held_back == 1 else "entries",
                were="was" if held_back == 1 else "were",
            )
        )
    return "\n".join(lines) if lines else None


def work(run: _Run, task: Task, today: date, time_zone: str) -> None:
    """One Business CEO turn on ``task``. Stop notes name the Business CEO."""
    try:
        _work(run, task, today, time_zone)
    except _Stop as stop:
        raise _Stop(_NOTES.get(stop.note, stop.note)) from None


def _work(run: _Run, task: Task, today: date, time_zone: str) -> None:
    name = assistant_name(run.db, run.owner_id)
    scope = task.scope or task.title
    kinds = scope_kinds(task)  # fixed when the task started (#58, #132)
    thread = _thread(run.db, task)
    if not any(m.role == "user" for m in thread):
        return

    plan = run.call(
        BUSINESS_CEO_ACTOR,
        partial(
            business_ceo.plan_task,
            run.gateway,
            owner_id=run.owner_id,
            assistant_name=name,
            scope=scope,
            thread=thread,
        ),
    )
    # The plan's reply is the CEO's own text, unchecked: marked as such,
    # since a business answer can carry claims (review finding 6).
    run.add("assistant", f"{plan.reply}\n\n{REPLY_NOT_VERIFIED}")
    run.record(
        BUSINESS_CEO_ACTOR,
        "agent.plan",
        {
            "department": plan.department.value if plan.department else "none",
            "prompt": plan.prompt_ref,
            "model_request_id": ref(plan.request_id),
        },
    )
    if plan.department is None:
        return
    if plan.department is not Department.STRATEGY_RESEARCH:  # pragma: no cover
        raise _Stop(NO_USABLE_RESULT)  # parse_plan already refuses this

    spec = departments.spec(plan.department)
    notes = ""
    for round_no in range(MAX_REVISIONS + 1):
        result = run.call(
            spec.actor,
            partial(
                strategy_research.run,
                run.gateway,
                owner_id=run.owner_id,
                assistant_name=name,
                scope=scope,
                brief=plan.brief,
                thread=thread,
                today=today,
                time_zone=time_zone,
                notes=notes,
            ),
        )
        run.record(
            spec.actor,
            "agent.work",
            {
                "round": round_no,
                "prompt": result.prompt_ref,
                "model_request_id": ref(result.request_id),
                "findings": len(result.findings),
                "options": len(result.options),
                "points": sum(len(o.points) for o in result.options),
                "questions": len(result.questions),
            },
        )
        result, blocked = check_scope(kinds, result)
        held = len(blocked)
        if blocked:
            run.record(
                SYSTEM_ACTOR, "scope.blocked", {"round": round_no, "blocked": blocked}
            )
            if not (result.findings or result.options or result.questions):
                notes = revision_note(kinds)
                continue
        claims = claims_of(result)
        checks = _verify(
            run, name, today, ZoneInfo(time_zone), thread, claims, claim_kinds(kinds)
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
            notes = (
                "\n".join(n for c in checks for n in c.notes) or "Check the findings."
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
            run.add("assistant", render_reply(review.reply, result))
            body = render_result(result, held)
            shown = run.add("assistant", body) if body is not None else None
            verification.store(
                run.db,
                owner_id=run.owner_id,
                report=report(STAKES, *checks, Check(Level.L3, passed=True)),
                subject=SUBJECT,
                # On the findings only (none: recorded, shown on nothing).
                message_id=shown.id if shown is not None and claims else None,
                task_id=run.task_id,
                round_no=round_no,
                actor=VERIFIER_ACTOR,
                claims=claims,
            )
            run.db.commit()
            return
        l3 = Check(Level.L3, passed=False, problems=(f"L3:{review.verdict.value}",))
        _store_round(run, report(STAKES, *checks, l3), round_no, claims, SUBJECT)
        if review.verdict is Verdict.REJECT:
            break
        notes = review.notes
    raise _Stop(NOT_ACCEPTED)


def _verify(
    run: _Run,
    name: str,
    today: date,
    zone: ZoneInfo,
    thread: Sequence[ThreadMessage],
    claims: Sequence[Claim],
    allowed_kinds: frozenset[str],
) -> list[Check]:
    """L0, L1 and, if they pass, L2 for one result's claims. L0 checks the
    claim kinds again, behind the scope guard."""
    texts = verification.source_text(thread)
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
                ),
            )
        )
    return checks
