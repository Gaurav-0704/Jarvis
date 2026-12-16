"""Daily checklist and briefs (#55).

Each owner's day, in their own time zone (``settings.time_zone``):

==============  =========  ======  ================================================
Job             Local time  Grace   What it does
==============  =========  ======  ================================================
checklist       00:00      24 h    Builds the day's checklist in code (no model)
morning_brief   07:30      4.5 h   Brief: one model call, cited; push
nudge           10:00,     45 min  Still-open items, rendered in code (no model);
                12:30,             push. Nothing open, nothing sent.
                15:00,
                17:30
evening_wrap_up 20:00      4 h     Wrap-up: one model call, cited; push
==============  =========  ======  ================================================

A slot is enqueued only inside its grace window, so a missed slot (the
service was down) isn't delivered hours late. Keys like
``morning_brief:2026-11-25`` make it run once per day.

The laptop host sleeps (Phase 4, #145, owner decision D6), so the windows
are a catch-up: on wake the day's checklist is built whenever it was
missed (until midnight), a missed morning brief still runs until 12:00 and
the evening wrap-up until midnight, each once. A missed nudge is dropped
after 45 minutes: a late reminder of the same list is noise. Briefs and
nudges build the checklist themselves if it doesn't exist yet, so the
order in which caught-up jobs run doesn't matter.

The checklist holds references only (commitments and accepted dates); the
text is read from those records when it's shown. A brief that can't be
written by the model (budget, kill switch on the agent's gate check, model
error, or output that cites something not on the checklist) falls back
to the same list rendered by code, so the owner always gets it. The
model-written brief is constrained output (#60): the model picks checklist
lines, their order and a fixed label; code renders every line from its
record. It is verified at L0-L2 (no CEO review).

Everything is posted to the owner's "Daily" task thread. Push text is
fixed per kind (``push.Kind``) and never includes checklist content.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import anyio.from_thread
from jarvis_verify import Check, Claim, Level, Report, Stakes, l0, l1, report, verify
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents import daily_brief
from jarvis_agents.daily_brief import Moment
from jarvis_agents.gateway import BudgetExceededError, Gateway, ProviderError
from jarvis_agents.output import AgentOutputError
from jarvis_core import (
    engineering_filing,
    execute_job,
    federation_reader,
    gate,
    jobs,
    verification,
    verifier_eval,
    web_research,
)
from jarvis_core.db.models import (
    DEFAULT_TIME_ZONE,
    ChecklistItem,
    Commitment,
    EmailItem,
    EmailMessage,
    GoogleConnection,
    Message,
    Person,
    PersonFact,
    Task,
    UserSettings,
)
from jarvis_core.google import jobs as google_jobs
from jarvis_core.jobs import Claimed, Handler
from jarvis_core.memory import extract as memory_extract
from jarvis_core.orchestrator import Clock, assistant_name
from jarvis_core.push import service as push
from jarvis_core.settings import Settings
from jarvis_guardian.dlp import Ref
from jarvis_guardian.policy import Decision

logger = logging.getLogger(__name__)

BRIEF_ACTOR = "agent:life_admin"
VERIFIER_ACTOR = "agent:verifier"
BRIEF_SUBJECT = "daily_brief"
DAILY_TITLE = "Daily"
DAILY_SCOPE = "The owner's daily checklist, briefs and nudges."
SOON_DAYS = 3
DATE_DAYS = 7
MAX_ITEMS = 20
NUDGE_ITEMS = 5
NOTHING_TODAY = "Nothing on your list today."


@dataclass(frozen=True)
class Slot:
    """One scheduled job in the owner's local day."""

    kind: str
    at: time
    grace: timedelta


SLOTS: tuple[Slot, ...] = (
    Slot("checklist", time(0, 0), timedelta(hours=24)),
    Slot("morning_brief", time(7, 30), timedelta(hours=4, minutes=30)),
    Slot("nudge", time(10, 0), timedelta(minutes=45)),
    Slot("nudge", time(12, 30), timedelta(minutes=45)),
    Slot("nudge", time(15, 0), timedelta(minutes=45)),
    Slot("nudge", time(17, 30), timedelta(minutes=45)),
    Slot("evening_wrap_up", time(20, 0), timedelta(hours=4)),
)


def _zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TIME_ZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TIME_ZONE)


def slot_key(slot: Slot, day: date) -> str:
    """The idempotency key: one per slot per local day."""
    if slot.kind == "nudge":
        return f"{day.isoformat()}T{slot.at.strftime('%H:%M')}"
    return day.isoformat()


def due_slots(local: datetime) -> list[tuple[Slot, str]]:
    """Slots whose grace window contains ``local`` (an aware local time)."""
    out = []
    for slot in SLOTS:
        start = datetime.combine(local.date(), slot.at, tzinfo=local.tzinfo)
        if start <= local < start + slot.grace:
            out.append((slot, slot_key(slot, local.date())))
    return out


def schedule_due(db: Session, now: datetime) -> int:
    """Enqueue every owner's due slots (kill switch off). Idempotent.
    Returns how many jobs were added."""
    added = 0
    owners = db.execute(
        select(UserSettings.owner_id, UserSettings.time_zone).where(
            UserSettings.kill_switch.is_(False)
        )
    ).all()
    for owner_id, zone in owners:
        local = now.astimezone(_zone(zone))
        for slot, key in due_slots(local):
            added += jobs.enqueue(db, owner_id=owner_id, kind=slot.kind, key=key)
    return added


# --- checklist ------------------------------------------------------------------


def daily_task(db: Session, owner_id: uuid.UUID) -> Task:
    """The owner's Daily thread, created on first use and reopened when it
    was marked done or cancelled: briefs keep posting to it, and Tasks shows
    open tasks by default, so a closed Daily thread was hidden (#344)."""
    row = db.scalar(
        select(UserSettings).where(UserSettings.owner_id == owner_id).with_for_update()
    )
    if row is not None and row.daily_task_id is not None:
        task = db.get(Task, row.daily_task_id)
        if task is not None:
            if task.status != "open":
                task.status = "open"
            return task
    task = Task(owner_id=owner_id, title=DAILY_TITLE, scope=DAILY_SCOPE)
    db.add(task)
    db.flush()
    if row is not None:
        row.daily_task_id = task.id
    return task


def hold_google(db: Session, owner_id: uuid.UUID) -> None:
    """Share-lock the owner's Google connection row until the transaction
    ends. A disconnect locks it to delete, so it waits for whatever holds
    this and then deletes or redacts what was written (#180, #509)."""
    db.execute(
        select(GoogleConnection.id)
        .where(GoogleConnection.owner_id == owner_id)
        .with_for_update(read=True)
    )


def build_checklist(db: Session, owner_id: uuid.UUID, day: date) -> int:
    """The day's checklist, in code from accepted records. Rebuilt in
    place, so a retried job gives the same result. Returns its length.

    Holds the owner's Google connection row (share lock) until the caller
    commits: a disconnect locks it to delete, so it waits for this build and
    then deletes the email rows the build added, instead of leaving them
    pointing at deleted email (#180)."""
    hold_google(db, owner_id)
    db.execute(
        delete(ChecklistItem).where(
            ChecklistItem.owner_id == owner_id, ChecklistItem.day == day
        )
    )
    entries: list[tuple[str, str]] = []
    open_items = db.scalars(
        select(Commitment)
        .where(Commitment.owner_id == owner_id, Commitment.status == "open")
        .order_by(Commitment.due.nulls_last(), Commitment.created_at)
    ).all()
    soon = day + timedelta(days=SOON_DAYS)
    for c in open_items:
        if c.due is None or c.due > soon:
            section = "open"
        elif c.due < day:
            section = "overdue"
        elif c.due == day:
            section = "today"
        else:
            section = "soon"
        entries.append((f"commitment:{c.id}", section))
    for fact in db.scalars(
        select(PersonFact).where(
            PersonFact.owner_id == owner_id,
            PersonFact.kind == "date",
            PersonFact.status == "accepted",
        )
    ):
        nxt = _next_occurrence(fact, day)
        if nxt is not None and nxt <= day + timedelta(days=DATE_DAYS):
            entries.append((f"fact:{fact.id}", "date"))
    entries += _email_entries(db, owner_id, day)
    order = {"overdue": 0, "today": 1, "date": 2, "soon": 3, "open": 4}
    entries.sort(key=lambda e: order[e[1]])
    for position, (item_ref, section) in enumerate(entries[:MAX_ITEMS]):
        db.add(
            ChecklistItem(
                owner_id=owner_id,
                day=day,
                ref=item_ref,
                section=section,
                position=position,
            )
        )
    db.flush()
    return min(len(entries), MAX_ITEMS)


# Email items (#163): how long each kind stays on the checklist.
EMAIL_OVERDUE_DAYS = 7  # a bill or deadline this far past drops off (#160)
EMAIL_OPEN_DAYS = 30
ORDER_UNDATED_DAYS = 7


def _email_section(item: EmailItem, received: date, day: date) -> str | None:
    """Where an email item sits on ``day``'s checklist, or ``None``."""
    when = item.on_date
    soon = day + timedelta(days=SOON_DAYS)
    if item.kind in ("bill", "deadline") and when is not None:
        if when < day:
            return "overdue" if (day - when).days <= EMAIL_OVERDUE_DAYS else None
        if when == day:
            return "today"
        if when <= soon:
            return "soon"
        return "open" if (when - day).days <= EMAIL_OPEN_DAYS else None
    if item.kind == "meeting" and when is not None:
        if when == day:
            return "today"
        return "date" if day < when <= day + timedelta(days=DATE_DAYS) else None
    if item.kind == "order":
        if when is None:
            fresh = (day - received).days <= ORDER_UNDATED_DAYS
            return "open" if fresh else None
        if when < day:
            return None
        return "today" if when == day else ("soon" if when <= soon else "open")
    return None


def _email_entries(
    db: Session, owner_id: uuid.UUID, day: date
) -> list[tuple[str, str]]:
    rows = db.execute(
        select(EmailItem, EmailMessage.received_at)
        .join(EmailMessage, EmailMessage.id == EmailItem.email_id)
        .where(EmailItem.owner_id == owner_id, EmailItem.status == "open")
        .order_by(EmailItem.on_date.nulls_last(), EmailItem.created_at)
    ).all()
    out = []
    for item, received_at in rows:
        section = _email_section(item, received_at.date(), day)
        if section is not None:
            out.append((f"email_item:{item.id}", section))
    return out


def short_domain(domain: str) -> str:
    """The registrable part of a sender domain (last two labels), at most 40
    characters: the sender chooses it, and it reaches the brief model, so it
    is kept too short to carry an instruction (review finding 3)."""
    labels = domain.split(".")
    short = ".".join(labels[-2:]) if len(labels) >= 2 else domain
    return short if len(short) <= 40 else "unknown"


def email_item_line(item: EmailItem, email: EmailMessage) -> str:
    """The checklist line for an email item, rendered by code from typed
    fields and the code-extracted sender domain. No email text."""
    source = short_domain(email.sender_domain)
    money = f": {item.currency} {item.amount}" if item.amount is not None else ""
    when = item.on_date.isoformat() if item.on_date else ""
    if item.kind == "bill":
        line = f"Bill from {source}{money}, due {when}"
    elif item.kind == "meeting":
        at = f" at {item.at_time}" if item.at_time else ""
        line = f"Meeting invite from {source} on {when}{at}"
    elif item.kind == "order":
        line = f"Order from {source}{money}" + (f", arriving {when}" if when else "")
    else:
        line = f"Deadline from {source}: {when}"
    return line + (" (flagged email)" if email.flags else "")


def ensure_checklist(db: Session, owner_id: uuid.UUID, day: date) -> None:
    """Rebuild the day's checklist from the records as they are now, so a
    commitment accepted or completed during the day shows (or drops out) in
    the next brief or nudge (#64 review). The midnight job builds the first
    version; building is idempotent."""
    build_checklist(db, owner_id, day)


def _next_occurrence(fact: PersonFact, day: date) -> date | None:
    if fact.month is None or fact.day is None:
        return None
    years = [fact.year] if fact.year else [day.year, day.year + 1]
    for year in years:
        try:
            when = date(year, fact.month, fact.day)
        except ValueError:  # 29 Feb in a non-leap year: the day before
            when = date(year, fact.month, fact.day - 1)
        if when >= day:
            return when
    return None


def checklist_lines(
    db: Session, owner_id: uuid.UUID, day: date, *, open_only: bool = True
) -> list[tuple[str, str]]:
    """(source ref, line) for the day's checklist, read from the live
    records. Done or dismissed commitments drop out when ``open_only``."""
    items = db.scalars(
        select(ChecklistItem)
        .where(ChecklistItem.owner_id == owner_id, ChecklistItem.day == day)
        .order_by(ChecklistItem.position)
    ).all()
    out = []
    for item in items:
        kind, _, raw_id = item.ref.partition(":")
        if kind == "commitment":
            c = db.get(Commitment, uuid.UUID(raw_id))
            if (
                c is None
                or c.owner_id != owner_id
                or (open_only and c.status != "open")
            ):
                continue
            out.append((item.ref, _commitment_line(c, item.section)))
        elif kind == "fact":
            f = db.get(PersonFact, uuid.UUID(raw_id))
            if f is None or f.owner_id != owner_id or f.status != "accepted":
                continue
            person = db.get(Person, f.person_id)
            who = f" ({person.name})" if person is not None else ""
            out.append((item.ref, f"{f.text}{who} on {f.month:02d}-{f.day:02d}"))
        elif kind == "email_item":
            e = db.get(EmailItem, uuid.UUID(raw_id))
            if (
                e is None
                or e.owner_id != owner_id
                or (open_only and e.status != "open")
            ):
                continue
            email = db.get(EmailMessage, e.email_id)
            if email is None:
                continue
            out.append((item.ref, email_item_line(e, email)))
    return out


def _commitment_line(c: Commitment, section: str) -> str:
    who = ""
    if c.who:
        who = {
            "by_me": f" (you to {c.who})",
            "to_me": f" (from {c.who})",
        }.get(c.direction, f" ({c.who})")  # a reminder about someone (#74)
    when = {
        "overdue": f", overdue since {c.due}",
        "today": ", due today",
        "soon": f", due {c.due}",
    }.get(section, f", due {c.due}" if c.due else "")
    return f"{c.what}{who}{when}"


# --- delivery ----------------------------------------------------------------------


def _local_day(db: Session, owner_id: uuid.UUID, now: datetime) -> date:
    zone = db.scalar(
        select(UserSettings.time_zone).where(UserSettings.owner_id == owner_id)
    )
    return now.astimezone(_zone(zone)).date()


def _job_day(job: Claimed) -> date:
    return date.fromisoformat(job.key[:10])


def _post_and_finish(
    db: Session,
    settings: Settings | None,
    job: Claimed,
    body: str,
    outcome: str,
    kind: push.Kind | None,
    now: datetime,
    desk: Report | None = None,
    claims: Sequence[Claim] = (),
) -> None:
    """Post to the Daily thread, push, and finish the job: one transaction,
    so a retry never posts twice. ``desk`` is stored as the message's
    verification (#56), with ``claims`` for provenance (#57)."""
    task = daily_task(db, job.owner_id)
    message = Message(
        owner_id=job.owner_id,
        task_id=task.id,
        role="assistant",
        body=body,
        created_at=Clock(now).next(),
    )
    db.add(message)
    db.flush()
    if desk is not None:
        verification.store(
            db,
            owner_id=job.owner_id,
            report=desk,
            subject=BRIEF_SUBJECT,
            message_id=message.id,
            task_id=task.id,
            claims=claims,
        )
    if not jobs.mark_done(db, job, outcome):
        db.rollback()  # another worker took it over: write nothing
        return
    if kind is not None and settings is not None:
        try:
            push.send(db, settings, owner_id=job.owner_id, kind=kind, now=now)
        except push.PushNotConfiguredError:
            pass
        except Exception as exc:
            logger.warning(
                "daily push failed",
                extra={"kind": kind.value, "error": type(exc).__name__},
            )


def _code_brief(moment: Moment, lines: list[tuple[str, str]]) -> str:
    title = "Morning brief" if moment is Moment.MORNING else "Evening wrap-up"
    lead = "Today:" if moment is Moment.MORNING else "Still open:"
    return "\n".join([title, "", lead, *(f"- {line}" for _, line in lines)])


def _model_brief(
    factory: sessionmaker[Session],
    gateway: Gateway[Any] | None,
    job: Claimed,
    moment: Moment,
    day: date,
    lines: list[tuple[str, str]],
) -> tuple[str, str, Report, list[Claim]] | None:
    """(message, outcome, report) from the model, verified at L0-L2, or
    None to use the code brief."""
    if gateway is None:
        return None
    with factory() as db, db.begin():
        verdict = gate.check(
            db,
            owner_id=job.owner_id,
            actor=BRIEF_ACTOR,
            action="checklist.read",
            target=Ref.of("job", job.id),
        )
        name = assistant_name(db, job.owner_id)
    if verdict.decision is not Decision.ALLOW:
        return None
    try:
        brief = anyio.from_thread.run(
            lambda: daily_brief.write_brief(
                gateway,
                owner_id=job.owner_id,
                assistant_name=name,
                moment=moment,
                today=day,
                items=lines,
            )
        )
        shown = {source for source, _ in lines}
        if any(line.source not in shown for line in brief.lines):
            msg = "brief names an item that isn't on the checklist"
            raise AgentOutputError(msg)
        desk = _verify_brief(factory, gateway, job, name, day, brief, lines)
    except (BudgetExceededError, ProviderError, AgentOutputError) as exc:
        logger.info("brief fell back to code", extra={"reason": type(exc).__name__})
        return None
    if desk is None:
        return None
    if not desk.passed:
        with factory() as db, db.begin():  # recorded for reject rates
            verification.store(
                db,
                owner_id=job.owner_id,
                report=desk,
                subject=BRIEF_SUBJECT,
                claims=_brief_claims(brief, lines),
            )
        logger.info("brief fell back to code", extra={"reason": "verification"})
        return None
    title = "Morning brief" if moment is Moment.MORNING else "Evening wrap-up"
    texts = dict(lines)
    body = [
        title,
        "",
        *(f"- {line.render(texts[line.source])}" for line in brief.lines),
    ]
    return "\n".join(body), "model", desk, _brief_claims(brief, lines)


def line_claims(lines: Sequence[tuple[str, str]]) -> list[Claim]:
    """Code-rendered lines as claims: each is one checklist item and cites
    the record it was read from."""
    return [
        Claim(ref=f"I{i + 1}", kind="checklist", text=line, sources=(source,))
        for i, (source, line) in enumerate(lines)
    ]


def _brief_claims(
    brief: daily_brief.Brief, lines: Sequence[tuple[str, str]]
) -> list[Claim]:
    """Each brief line as a claim: the code-rendered text of the item it
    shows, citing that item."""
    texts = dict(lines)
    return [
        Claim(
            ref=f"I{i + 1}",
            kind="brief",
            text=line.render(texts[line.source]),
            sources=(line.source,),
        )
        for i, line in enumerate(brief.lines)
    ]


def _verify_brief(
    factory: sessionmaker[Session],
    gateway: Gateway[Any],
    job: Claimed,
    name: str,
    day: date,
    brief: daily_brief.Brief,
    lines: list[tuple[str, str]],
) -> Report | None:
    """L0, L1 and L2 for a model-written brief (no CEO in the loop, so no
    L3). None if the verifier isn't allowed to run (kill switch)."""
    texts = dict(lines)
    claims = _brief_claims(brief, lines)
    grounding = l1(claims, texts)
    checks = [l0(claims, owns=lambda src: src in texts, today=day), grounding]
    if all(c.passed for c in checks):
        with factory() as db, db.begin():
            verdict = gate.check(
                db,
                owner_id=job.owner_id,
                actor=VERIFIER_ACTOR,
                action="checklist.read",
                target=Ref.of("job", job.id),
            )
        if verdict.decision is not Decision.ALLOW:
            return None
        checks.append(
            anyio.from_thread.run(
                lambda: verify(
                    gateway,
                    owner_id=job.owner_id,
                    assistant_name=name,
                    stakes=Stakes.ROUTINE,
                    today=day,
                    claims=claims,
                    source_text=texts,
                    flagged={code.partition(":")[0] for code in grounding.flags},
                )
            )
        )
    return report(Stakes.ROUTINE, *checks)


CODE_ONLY = report(Stakes.LOW, Check(Level.L0, passed=True))


def _lines_gone(
    lines: Sequence[tuple[str, str]], live: Sequence[tuple[str, str]]
) -> bool:
    """Whether any line read earlier is no longer on the live list. A
    disconnect deletes email items and the suggestions made from them
    (``commitment:`` lines that carry email text), so every ref counts, not
    only ``email_item:`` ones (#509 review)."""
    now_there = {ref for ref, _ in live}
    return any(ref not in now_there for ref, _ in lines)


def handlers(
    gateway: Gateway[Any] | None,
    settings: Settings | None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Handler]:
    """The job handlers, bound to this process's gateway and settings."""

    def checklist(factory: sessionmaker[Session], job: Claimed) -> str | None:
        with factory() as db, db.begin():
            count = build_checklist(db, job.owner_id, _job_day(job))
            jobs.mark_done(db, job, f"items:{count}")
        return None

    def brief(moment: Moment, kind: push.Kind) -> Handler:
        def run(factory: sessionmaker[Session], job: Claimed) -> str | None:
            day = _job_day(job)
            with factory() as db, db.begin():
                ensure_checklist(db, job.owner_id, day)
                lines = checklist_lines(db, job.owner_id, day)
            if not lines:
                with factory() as db, db.begin():
                    _post_and_finish(
                        db, settings, job, NOTHING_TODAY, "empty", None, now()
                    )
                return None
            written = _model_brief(factory, gateway, job, moment, day, lines)
            body, outcome, desk, claims = written or (
                _code_brief(moment, lines),
                "code",
                CODE_ONLY,  # rendered by code from accepted records
                line_claims(lines),
            )
            with factory() as db, db.begin():
                # The model ran with no transaction open, so a disconnect may
                # have deleted email items, or suggestions made from them,
                # since the lines were read. Hold the connection as the build
                # does, and if any line is gone, post the code-rendered brief
                # from the live lines instead (#509).
                # The share lock is held until this transaction commits, and
                # _post_and_finish sends the push inside it, so a disconnect
                # started now waits behind the push service's timeouts too.
                hold_google(db, job.owner_id)
                live = checklist_lines(db, job.owner_id, day)
                if _lines_gone(lines, live):
                    if not live:
                        _post_and_finish(
                            db, settings, job, NOTHING_TODAY, "empty", None, now()
                        )
                        return None
                    body, outcome, desk, claims = (
                        _code_brief(moment, live),
                        "code",
                        CODE_ONLY,
                        line_claims(live),
                    )
                _post_and_finish(
                    db, settings, job, body, outcome, kind, now(), desk, claims
                )
            return None

        return run

    def nudge(factory: sessionmaker[Session], job: Claimed) -> str | None:
        # Code only: no model call, ever.
        day = _job_day(job)
        # One transaction: the build holds the Google connection (#180)
        # until the nudge is posted, so a racing disconnect waits and then
        # redacts it. Split in two, email lines could be posted after the
        # disconnect's redaction pass (#509). A disconnect may wait behind
        # the push sends; that is the price.
        with factory() as db, db.begin():
            ensure_checklist(db, job.owner_id, day)
            lines = checklist_lines(db, job.owner_id, day)
            if not lines:
                jobs.mark_done(db, job, "nothing_open")
                return None
            shown = lines[:NUDGE_ITEMS]
            more = len(lines) - len(shown)
            body = "\n".join(
                [
                    "Still on your list:",
                    *(f"- {line}" for _, line in shown),
                    *([f"(and {more} more)"] if more else []),
                ]
            )
            _post_and_finish(
                db,
                settings,
                job,
                body,
                f"items:{len(lines)}",
                push.Kind.NUDGE,
                now(),
                CODE_ONLY,
                line_claims(shown),
            )
        return None

    return {
        "checklist": checklist,
        "morning_brief": brief(Moment.MORNING, push.Kind.MORNING_BRIEF),
        "verifier_eval": verifier_eval.handler(gateway, settings),
        "nudge": nudge,
        "evening_wrap_up": brief(Moment.EVENING, push.Kind.EVENING_WRAP_UP),
    }


def tick(
    factory: sessionmaker[Session],
    gateway: Gateway[Any] | None,
    settings: Settings | None,
    now: datetime | None = None,
) -> int:
    """One scheduler and worker pass: enqueue due slots, run due jobs."""
    at = now or datetime.now(UTC)
    with factory() as db, db.begin():
        schedule_due(db, at)
        google_jobs.schedule_due(db, at, settings)
        web_research.schedule_due(db)
        memory_extract.schedule_due(db, at, settings)
        if settings is not None:
            web_research.purge_expired(db, settings.web_page_retention_days, at)
        engineering_filing.sweep(db)
    return run_jobs(factory, gateway, settings)


def run_jobs(
    factory: sessionmaker[Session],
    gateway: Gateway[Any] | None,
    settings: Settings | None,
) -> int:
    """Run due jobs only: what the worker does when woken (#385)."""
    return jobs.run_due(
        factory,
        {
            **handlers(gateway, settings),
            **google_jobs.handlers(gateway, settings),
            **execute_job.handlers(settings),
            **web_research.handlers(gateway),
            **federation_reader.handlers(gateway),
            **memory_extract.handlers(gateway, settings),
        },
    )
