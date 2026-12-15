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

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from jarvis_agents.abilities import fold
from jarvis_core.daily import email_item_line
from jarvis_core.db.models import (
    CalendarEvent,
    Commitment,
    EmailItem,
    EmailMessage,
    Person,
    PersonFact,
    Task,
)

PAST_DAYS = 30
AHEAD_DAYS = 14
INBOX_PAST_DAYS = 7
MAX_LINES = 30  # life_admin.MAX_FACTS
MAX_PEOPLE = 5  # named people whose cards are read
PER_PERSON = 8
WAITING = " (suggested, not accepted yet)"


@dataclass(frozen=True)
class OwnerFacts:
    """(source ref, line) pairs, most relevant first; ``from_email`` says
    whether any came from the inbox reader (a Google disconnect then
    redacts the task, as for Personal Finance)."""

    lines: tuple[tuple[str, str], ...]
    from_email: bool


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
    out: dict[str, str] = {}

    def add(ref: str, line: str) -> None:
        if len(out) < MAX_LINES:
            out.setdefault(ref, line)

    commitments = db.scalars(
        select(Commitment)
        .where(
            Commitment.owner_id == owner_id,
            Commitment.status.in_(("open", "suggested")),
        )
        .order_by(Commitment.due.nulls_last(), Commitment.created_at)
    ).all()
    tasks = db.scalars(
        select(Task)
        .where(Task.owner_id == owner_id, Task.status == "open")
        .order_by(Task.created_at)
    ).all()

    # 1. The people the owner names, with what their cards and lists hold.
    people = [
        p
        for p in db.scalars(
            select(Person)
            .where(Person.owner_id == owner_id, Person.status == "known")
            .order_by(Person.created_at)
        ).all()
        if _named(text, p.name)
    ][:MAX_PEOPLE]
    for person in people:
        before = len(out)
        add(f"person:{person.id}", f"{person.name} is in People")
        for fact in db.scalars(
            select(PersonFact)
            .where(
                PersonFact.owner_id == owner_id,
                PersonFact.person_id == person.id,
                PersonFact.status == "accepted",
            )
            .order_by(PersonFact.created_at)
        ).all():
            if len(out) - before < PER_PERSON:
                add(f"fact:{fact.id}", fact_line(fact, person.name))
        for c in commitments:
            if len(out) - before < PER_PERSON and (
                c.person_id == person.id or _named(fold(c.who or ""), person.name)
            ):
                add(f"commitment:{c.id}", commitment_line(c))
        for t in tasks:
            if (
                len(out) - before < PER_PERSON
                and t.id != task_id
                and _named(fold(t.title), person.name)
            ):
                add(f"task:{t.id}", f"Open task: {t.title}")

    # 2. Open promises and reminders in the window, then those waiting.
    start, end = today - timedelta(days=PAST_DAYS), today + timedelta(days=AHEAD_DAYS)
    for c in commitments:
        if c.status == "open" and (c.due is None or start <= c.due <= end):
            add(f"commitment:{c.id}", commitment_line(c))
    for c in commitments:
        if c.status == "suggested" and (c.due is None or start <= c.due <= end):
            add(f"commitment:{c.id}", commitment_line(c))

    # 3. The assistant's calendar and people's dates, over the next days.
    first = datetime.combine(today, time.min, zone)
    for event in db.scalars(
        select(CalendarEvent)
        .where(
            CalendarEvent.owner_id == owner_id,
            CalendarEvent.status.in_(("proposed", "confirmed")),
            CalendarEvent.starts_at >= first,
            CalendarEvent.starts_at < first + timedelta(days=AHEAD_DAYS),
        )
        .order_by(CalendarEvent.starts_at)
    ).all():
        add(f"event:{event.id}", event_line(event, zone))
    names = {
        p.id: p.name
        for p in db.scalars(select(Person).where(Person.owner_id == owner_id)).all()
    }
    dated = []
    for fact in db.scalars(
        select(PersonFact).where(
            PersonFact.owner_id == owner_id,
            PersonFact.kind == "date",
            PersonFact.status == "accepted",
        )
    ).all():
        when = _next(fact, today)
        if when is not None and when <= end:
            dated.append((when, fact))
    for _, fact in sorted(dated, key=lambda d: d[0]):
        add(f"fact:{fact.id}", fact_line(fact, names.get(fact.person_id, "Someone")))

    # 4. What the inbox reader pulled out, open and in the window.
    from_email = False
    for item, email in db.execute(
        select(EmailItem, EmailMessage)
        .join(EmailMessage, EmailMessage.id == EmailItem.email_id)
        .where(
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
        .order_by(EmailItem.on_date.nulls_last(), EmailItem.created_at)
    ).all():
        if len(out) < MAX_LINES:
            add(f"email_item:{item.id}", f"Inbox: {email_item_line(item, email)}")
            from_email = True
    return OwnerFacts(lines=tuple(out.items()), from_email=from_email)
