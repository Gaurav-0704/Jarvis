"""What the app already holds, as facts for Life Admin (#619, #618).

Life Admin answered from the task's thread only, so "Who is Niha?" got "I
couldn't find anything on record" while Niha was in People with open
reminders, and "What have I promised people this week?" found no promises
while Commitments held some. Now it gets these lines as its facts block,
the way Personal Finance gets its bill lines:

- the People cards of the people the owner names (their accepted wants
  and dates, their promises and reminders, open tasks naming them);
- open promises and reminders due from ``PAST_DAYS`` ago to ``AHEAD_DAYS``
  ahead (or undated), then the ones still waiting to be accepted;
- the assistant's calendar (the app-created one, never the owner's own
  Google Calendar) and people's dates over the next ``AHEAD_DAYS``;
- what the inbox reader pulled out (bills, orders, meetings, deadlines),
  open and dated in the same window.

Sections 2-4 are read only when the question needs them (code decides by
keywords, :func:`needs`), each query is limited in SQL, and each section
holds at most ``SECTION_MAX`` lines (#640 review, minimisation).

A line is *settled* when the owner accepted or confirmed it (a known
person, an accepted fact, an open promise, a confirmed event, an open
task, an inbox item). A note citing only settled lines may answer a Life
Admin question; one citing a suggested promise or a proposed event is held
back, since those can come from injected text (#640 review).

A cap that cuts a list says so on the last line shown ("showing 10 of
37"), so an answer never reads a cut list as everything on record.

Any line from the inbox, or from a record made in (or an open task that
is) a task that saw inbox facts, marks the facts ``from_email``, so a
Google disconnect redacts the asking task too.

People are found by keyed name hash from the question's word groups, an
exact hit however many people there are.

Every line is written by code from typed records: names, dates, statuses,
and the owner's own record text, never email text (ADR 0014). Each has its
source ref, so an item that uses it cites the record (rule 6). The owner's
own records may still hold text that came from elsewhere, so the block is
quoted as content, like every other block.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from jarvis_agents.abilities import fold
from jarvis_core.daily import email_item_line
from jarvis_core.db import sealed
from jarvis_core.db.models import (
    AuditLogEntry,
    CalendarEvent,
    Commitment,
    EmailItem,
    EmailMessage,
    Person,
    PersonFact,
    Task,
)
from jarvis_core.personal_marks import FACTS_USED

PAST_DAYS = 30
AHEAD_DAYS = 14
INBOX_PAST_DAYS = 7
MAX_LINES = 30  # life_admin.MAX_FACTS
MAX_PEOPLE = 5  # named people whose cards are read
PER_PERSON = 8
SECTION_MAX = 10  # lines per section 2-4
SCAN = 200  # rows read where a sealed field must be matched in code
MAX_GROUPS = 300  # word groups of a question looked up as names
WAITING = " (suggested, not accepted yet)"


@dataclass(frozen=True)
class OwnerFacts:
    """(source ref, line) pairs, most relevant first; ``from_email`` says
    whether any came from the inbox reader (a Google disconnect then
    redacts the task, as for Personal Finance)."""

    lines: tuple[tuple[str, str], ...]
    from_email: bool
    settled: frozenset[str] = frozenset()


_SOON = r"week|weekend|today|tomorrow|tonight|coming\s+up|upcoming|plan|next|soon|month"
_DAYS = r"monday|tuesday|wednesday|thursday|friday|saturday|sunday"
# Which of sections 2-4 a question needs, by its words.
_NEEDS = {
    "promises": re.compile(
        rf"\b(?:promis\w*|remind\w*|owe\w*|to-?dos?|to\s+do|commit\w*|due|"
        rf"follow\s+up|pending|forg[eo]t\w*|said\s+i|would\s+do|will\s+do|"
        rf"{_SOON}|{_DAYS})\b"
    ),
    "dates": re.compile(
        rf"\b(?:calend[ae]rs?|schedule|agenda|events?|appointments?|meetings?|"
        rf"birthdays?|anniversar\w*|dates?|when|free|busy|trips?|travel|"
        rf"{_SOON}|{_DAYS})\b"
    ),
    "inbox": re.compile(
        rf"\b(?:bills?|orders?|deliver\w*|parcels?|packages?|e-?mails?|inbox|"
        rf"mails?|deadlines?|meetings?|pay\w*|flights?|trips?|travel|bookings?|"
        rf"{_SOON}|{_DAYS})\b"
    ),
}


def needs(words: str) -> frozenset[str]:
    """The sections (promises, dates, inbox) a question needs."""
    text = fold(words)
    return frozenset(k for k, rx in _NEEDS.items() if rx.search(text))


def _named(text: str, name: str) -> bool:
    """Whether ``name`` appears in ``text`` as whole words."""
    folded = fold(name).strip()
    if not folded:
        return False
    return re.search(rf"(?<!\w){re.escape(folded)}(?!\w)", text) is not None


def _who(c: Commitment) -> str:
    if not c.who:
        return ""
    return {
        "by_me": f" (you to {c.who})",
        "to_me": f" (from {c.who})",
    }.get(c.direction, f" (about {c.who})")


def commitment_line(c: Commitment) -> str:
    """A promise or reminder as the owner would read it."""
    kind = "Promise" if c.direction in ("by_me", "to_me") else "Reminder"
    when = f", due {c.due.isoformat()}" if c.due else ""
    waiting = WAITING if c.status == "suggested" else ""
    return f"{kind}: {c.what}{_who(c)}{when}{waiting}"


def _next(fact: PersonFact, day: date) -> date | None:
    if fact.month is None or fact.day is None:
        return None
    for year in [fact.year] if fact.year else [day.year, day.year + 1]:
        try:
            when = date(year, fact.month, fact.day)
        except ValueError:  # 29 Feb in a non-leap year: the day before
            when = date(year, fact.month, fact.day - 1)
        if when >= day:
            return when
    return None


def fact_line(fact: PersonFact, name: str) -> str:
    """A want or date on a People card."""
    if fact.kind == "want":
        return f"{name} wants: {fact.text}"
    year = f"{fact.year}-" if fact.year else ""
    on = f" on {year}{fact.month:02d}-{fact.day:02d}" if fact.month and fact.day else ""
    return f"{name}: {fact.text}{on}"


def event_line(event: CalendarEvent, zone: ZoneInfo) -> str:
    """An event on the assistant's calendar, in the owner's time zone."""
    start = event.starts_at.astimezone(zone)
    where = f", {event.location}" if event.location else ""
    waiting = " (proposed, not confirmed yet)" if event.status == "proposed" else ""
    return (
        f"Assistant's calendar: {event.title}, {start:%A %Y-%m-%d %H:%M}"
        f"{where}{waiting}"
    )


def _inbox_tasks(db: Session, owner_id: uuid.UUID, task_ids: set[uuid.UUID]) -> bool:
    """Whether any of ``task_ids`` saw inbox facts (the ``agent.facts_used``
    marker). Reads only the markers of these tasks, so it's bounded."""
    if not task_ids:
        return False
    return (
        db.scalar(
            select(AuditLogEntry.id)
            .where(
                AuditLogEntry.owner_id == owner_id,
                AuditLogEntry.action == FACTS_USED,
                AuditLogEntry.target.in_([f"task:{t}" for t in task_ids]),
            )
            .limit(1)
        )
        is not None
    )


def _email_source(source_ref: str | None) -> bool:
    return bool(source_ref and source_ref.startswith(("email_item:", "email:")))


def _name_groups(text: str) -> list[str]:
    """The question's word groups of one to three words ("zara", "zara
    khan"), possessives trimmed: candidate names, looked up by hash."""
    words = [re.sub(r"'s$", "", w) for w in re.findall(r"[^\W\d_][\w'-]*", text)]
    groups = {
        " ".join(words[i : i + n]) for n in (1, 2, 3) for i in range(len(words) - n + 1)
    }
    return sorted(groups)[:MAX_GROUPS]


def _cut(shown: int, total: int, what: str) -> str:
    return f" (showing {shown} of {total} {what})" if total > shown else ""


def owner_facts(
    db: Session,
    owner_id: uuid.UUID,
    *,
    today: date,
    zone: ZoneInfo,
    words: str,
    task_id: uuid.UUID | None = None,
) -> OwnerFacts:
    """The owner's records relevant to ``words`` (the scope and the owner's
    messages), at most ``MAX_LINES``. ``task_id`` is the asking task,
    left out of the open tasks."""
    text = fold(words)
    wanted = needs(words)
    out: dict[str, str] = {}
    settled: set[str] = set()
    tainted = False
    made_in: set[uuid.UUID] = set()  # tasks that made a shown record

    def add(
        ref: str,
        line: str,
        *,
        ok: bool,
        inbox: bool = False,
        task: uuid.UUID | None = None,
    ) -> bool:
        nonlocal tainted
        if len(out) >= MAX_LINES or ref in out:
            return False
        out[ref] = line
        if ok:
            settled.add(ref)
        tainted = tainted or inbox
        if task is not None:
            made_in.add(task)
        return True

    def add_commitment(c: Commitment, suffix: str = "") -> bool:
        return add(
            f"commitment:{c.id}",
            commitment_line(c) + suffix,
            ok=c.status == "open",
            inbox=_email_source(c.source_ref),
            task=c.task_id,
        )

    def mark_last(ref: str | None, suffix: str) -> None:
        if ref is not None and suffix:
            out[ref] += suffix

    # 1. The people the owner names, looked up by keyed name hash (an exact
    # hit however many people there are), with what their cards hold.
    hashes = [h for g in _name_groups(text) for h in sealed.name_hashes(owner_id, g)]
    people = (
        db.scalars(
            select(Person)
            .where(
                Person.owner_id == owner_id,
                Person.status == "known",
                Person.name_hash.in_(hashes),
            )
            .order_by(Person.created_at)
            .limit(MAX_PEOPLE)
        ).all()
        if hashes
        else []
    )
    for person in people:
        before = len(out)
        person_ref = f"person:{person.id}"
        add(person_ref, f"{person.name} is in People", ok=True)
        for fact in db.scalars(
            select(PersonFact)
            .where(
                PersonFact.owner_id == owner_id,
                PersonFact.person_id == person.id,
                PersonFact.status == "accepted",
            )
            .order_by(PersonFact.created_at)
            .limit(PER_PERSON)
        ).all():
            add(
                f"fact:{fact.id}",
                fact_line(fact, person.name),
                ok=True,
                inbox=_email_source(fact.source_ref),
                task=fact.task_id,
            )
        # Their promises: linked to the card (in SQL), due soonest first.
        linked = (
            Commitment.owner_id == owner_id,
            Commitment.status.in_(("open", "suggested")),
            Commitment.person_id == person.id,
        )
        total = db.scalar(select(func.count()).where(*linked)) or 0
        shown = 0
        for c in db.scalars(
            select(Commitment)
            .where(*linked)
            .order_by(Commitment.due.nulls_last(), Commitment.created_at.desc())
            .limit(PER_PERSON)
        ).all():
            if len(out) - before < PER_PERSON and add_commitment(c):
                shown += 1
        # Promises naming them but not linked to the card ("who" is sealed):
        # the soonest are read and matched in code.
        for c in db.scalars(
            select(Commitment)
            .where(
                Commitment.owner_id == owner_id,
                Commitment.status.in_(("open", "suggested")),
                Commitment.person_id.is_(None),
            )
            .order_by(Commitment.due.nulls_last(), Commitment.created_at.desc())
            .limit(SCAN)
        ).all():
            if (
                len(out) - before < PER_PERSON
                and _named(fold(c.who or ""), person.name)
                and add_commitment(c)
            ):
                shown += 1
        mark_last(person_ref, _cut(shown, total, "promises and reminders about them"))
        # Open tasks naming them: titles are sealed, so the newest are read
        # and matched in code; a cut says so.
        open_tasks = (Task.owner_id == owner_id, Task.status == "open")
        searched = db.scalars(
            select(Task).where(*open_tasks).order_by(Task.created_at.desc()).limit(SCAN)
        ).all()
        for t in searched:
            if (
                len(out) - before < PER_PERSON
                and t.id != task_id
                and _named(fold(t.title), person.name)
            ):
                add(f"task:{t.id}", f"Open task: {t.title}", ok=True, task=t.id)
        all_tasks = db.scalar(select(func.count()).where(*open_tasks)) or 0
        if all_tasks > SCAN:
            mark_last(
                person_ref, f" (open tasks searched: the newest {SCAN} of {all_tasks})"
            )

    start, end = today - timedelta(days=PAST_DAYS), today + timedelta(days=AHEAD_DAYS)
    first = datetime.combine(today, time.min, zone)

    # 2. Open promises and reminders in the window, then those waiting.
    if "promises" in wanted:
        window = (
            Commitment.owner_id == owner_id,
            Commitment.status.in_(("open", "suggested")),
            or_(Commitment.due.is_(None), Commitment.due.between(start, end)),
        )
        total = db.scalar(select(func.count()).where(*window)) or 0
        shown, last = 0, None
        for status in ("open", "suggested"):
            for c in db.scalars(
                select(Commitment)
                .where(*window, Commitment.status == status)
                .order_by(Commitment.due.nulls_last(), Commitment.created_at.desc())
                .limit(SECTION_MAX)
            ).all():
                if shown < SECTION_MAX and add_commitment(c):
                    shown, last = shown + 1, f"commitment:{c.id}"
        mark_last(last, _cut(shown, total, "promises and reminders, soonest first"))

    # 3. The assistant's calendar and people's dates, over the next days.
    if "dates" in wanted:
        upcoming = (
            CalendarEvent.owner_id == owner_id,
            CalendarEvent.status.in_(("proposed", "confirmed")),
            CalendarEvent.starts_at >= first,
            CalendarEvent.starts_at < first + timedelta(days=AHEAD_DAYS),
        )
        total = db.scalar(select(func.count()).where(*upcoming)) or 0
        shown, last = 0, None
        for event in db.scalars(
            select(CalendarEvent)
            .where(*upcoming)
            .order_by(CalendarEvent.starts_at)
            .limit(SECTION_MAX)
        ).all():
            if add(
                f"event:{event.id}",
                event_line(event, zone),
                ok=event.status == "confirmed",
                inbox=_email_source(event.source_ref),
            ):
                shown, last = shown + 1, f"event:{event.id}"
        mark_last(last, _cut(shown, total, "events, soonest first"))
        dated = []
        for fact in db.scalars(
            select(PersonFact)
            .where(
                PersonFact.owner_id == owner_id,
                PersonFact.kind == "date",
                PersonFact.status == "accepted",
                PersonFact.month.is_not(None),
            )
            .limit(SCAN)
        ).all():
            when = _next(fact, today)
            if when is not None and when <= end:
                dated.append((when, fact))
        dated.sort(key=lambda d: d[0])
        names = {
            p.id: p.name
            for p in db.scalars(
                select(Person).where(
                    Person.owner_id == owner_id,
                    Person.id.in_([f.person_id for _, f in dated[:SECTION_MAX]]),
                )
            ).all()
        }
        n, last = 0, None
        for _, fact in dated:
            if n < SECTION_MAX and add(
                f"fact:{fact.id}",
                fact_line(fact, names.get(fact.person_id, "Someone")),
                ok=True,
                inbox=_email_source(fact.source_ref),
                task=fact.task_id,
            ):
                n, last = n + 1, f"fact:{fact.id}"
        mark_last(last, _cut(n, len(dated), "dates, soonest first"))

    # 4. What the inbox reader pulled out, open and in the window.
    if "inbox" in wanted:
        found = (
            EmailItem.owner_id == owner_id,
            EmailMessage.owner_id == owner_id,
            EmailItem.status == "open",
            or_(
                EmailItem.on_date.between(today - timedelta(days=INBOX_PAST_DAYS), end),
                (EmailItem.on_date.is_(None))
                & (EmailItem.kind == "order")
                & (EmailItem.created_at >= first - timedelta(days=INBOX_PAST_DAYS)),
            ),
        )
        joined = (
            select(func.count())
            .select_from(EmailItem)
            .join(EmailMessage, EmailMessage.id == EmailItem.email_id)
        )
        total = db.scalar(joined.where(*found)) or 0
        shown, last = 0, None
        for item, email in db.execute(
            select(EmailItem, EmailMessage)
            .join(EmailMessage, EmailMessage.id == EmailItem.email_id)
            .where(*found)
            .order_by(EmailItem.on_date.nulls_last(), EmailItem.created_at)
            .limit(SECTION_MAX)
        ).all():
            if add(
                f"email_item:{item.id}",
                f"Inbox: {email_item_line(item, email)}",
                ok=True,
                inbox=True,
            ):
                shown, last = shown + 1, f"email_item:{item.id}"
        mark_last(last, _cut(shown, total, "inbox items, soonest first"))

    tainted = tainted or _inbox_tasks(db, owner_id, made_in)
    return OwnerFacts(
        lines=tuple(out.items()), from_email=tainted, settled=frozenset(settled)
    )
