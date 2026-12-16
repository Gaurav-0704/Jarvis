"""Provenance (#57): turning source refs into links the app can open.

Every claim carries a source ref (rule 6):

==============  =========================================  ======================
Ref             What it is                                  App link
==============  =========================================  ======================
message:<id>    a chat or task message                      /chat or /task/<id>
capture:<id>    a quick capture                             /task/<capture task>
commitment:<id> a stored commitment (checklist, briefs)     /commitments/<id>
fact:<id>       a fact on a person's card                   /people/<person id>
email:<id>      a synced email (untrusted, ADR 0014)        /email/<id>
email_item:<id> an item the inbox reader found in an email  /email/<email id>
web:<id>        a page the owner approved, as the web       /task/<task id>
                reader read it (untrusted, ADR 0029)
person:<id>     a person in People (#619)                   /people/<id>
task:<id>       an open task (#619)                         /task/<id>
event:<id>      an event on the assistant's calendar (#618) /calendar#event-<id>
==============  =========================================  ======================

Resolution is owner-scoped: a ref to another owner's data, or to nothing,
resolves to ``None`` (rule 10), so the app shows "source unavailable"
rather than another person's data. Links carry ids only, never text.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from jarvis_core.db.models import (
    CalendarEvent,
    Capture,
    Commitment,
    EmailItem,
    EmailMessage,
    Message,
    Person,
    PersonFact,
    Task,
    WebPage,
)

KINDS = (
    "message",
    "capture",
    "commitment",
    "fact",
    "email",
    "email_item",
    "web",
    "person",
    "task",
    "event",
)


@dataclass(frozen=True)
class SourceLink:
    """Where a source ref points, for the app."""

    ref: str
    kind: str
    link: str
    created_at: datetime


def _parse(ref: str) -> tuple[str, uuid.UUID] | None:
    kind, _, raw = ref.partition(":")
    if kind not in KINDS:
        return None
    try:
        return kind, uuid.UUID(raw)
    except ValueError:
        return None


def resolve_many(
    db: Session, owner_id: uuid.UUID, refs: Iterable[str]
) -> dict[str, SourceLink]:
    """Links for the refs that exist and belong to ``owner_id``. Others are
    simply absent from the result."""
    wanted: dict[str, list[uuid.UUID]] = {k: [] for k in KINDS}
    for ref in dict.fromkeys(refs):
        parsed = _parse(ref)
        if parsed is not None:
            wanted[parsed[0]].append(parsed[1])
    out: dict[str, SourceLink] = {}
    if wanted["message"]:
        for m in db.execute(
            select(Message.id, Message.task_id, Message.created_at).where(
                Message.owner_id == owner_id, Message.id.in_(wanted["message"])
            )
        ):
            where = f"/task/{m.task_id}" if m.task_id else "/chat"
            ref = f"message:{m.id}"
            out[ref] = SourceLink(
                ref, "message", f"{where}#message-{m.id}", m.created_at
            )
    if wanted["capture"]:
        for c in db.execute(
            select(Capture.id, Capture.task_id, Capture.created_at).where(
                Capture.owner_id == owner_id, Capture.id.in_(wanted["capture"])
            )
        ):
            ref = f"capture:{c.id}"
            where = f"/task/{c.task_id}" if c.task_id else "/tasks"
            out[ref] = SourceLink(ref, "capture", where, c.created_at)
    if wanted["commitment"]:
        for k in db.execute(
            select(Commitment.id, Commitment.created_at).where(
                Commitment.owner_id == owner_id, Commitment.id.in_(wanted["commitment"])
            )
        ):
            ref = f"commitment:{k.id}"
            out[ref] = SourceLink(
                ref, "commitment", f"/commitments/{k.id}", k.created_at
            )
    if wanted["fact"]:
        for f in db.execute(
            select(PersonFact.id, PersonFact.person_id, PersonFact.created_at).where(
                PersonFact.owner_id == owner_id, PersonFact.id.in_(wanted["fact"])
            )
        ):
            ref = f"fact:{f.id}"
            out[ref] = SourceLink(
                ref, "fact", f"/people/{f.person_id}#fact-{f.id}", f.created_at
            )
    if wanted["email"]:
        for e in db.execute(
            select(EmailMessage.id, EmailMessage.received_at).where(
                EmailMessage.owner_id == owner_id, EmailMessage.id.in_(wanted["email"])
            )
        ):
            ref = f"email:{e.id}"
            out[ref] = SourceLink(ref, "email", f"/email/{e.id}", e.received_at)
    if wanted["email_item"]:
        for i in db.execute(
            select(EmailItem.id, EmailItem.email_id, EmailItem.created_at).where(
                EmailItem.owner_id == owner_id, EmailItem.id.in_(wanted["email_item"])
            )
        ):
            ref = f"email_item:{i.id}"
            out[ref] = SourceLink(
                ref, "email_item", f"/email/{i.email_id}", i.created_at
            )
    if wanted["web"]:
        for w in db.execute(
            select(WebPage.id, WebPage.task_id, WebPage.fetched_at).where(
                WebPage.owner_id == owner_id,
                WebPage.id.in_(wanted["web"]),
                WebPage.read_status == "read",
            )
        ):
            ref = f"web:{w.id}"
            where = f"/task/{w.task_id}" if w.task_id else "/approvals"
            out[ref] = SourceLink(ref, "web", f"{where}#web-{w.id}", w.fetched_at)
    if wanted["person"]:
        for p in db.execute(
            select(Person.id, Person.created_at).where(
                Person.owner_id == owner_id, Person.id.in_(wanted["person"])
            )
        ):
            ref = f"person:{p.id}"
            out[ref] = SourceLink(ref, "person", f"/people/{p.id}", p.created_at)
    if wanted["task"]:
        for t in db.execute(
            select(Task.id, Task.created_at).where(
                Task.owner_id == owner_id, Task.id.in_(wanted["task"])
            )
        ):
            ref = f"task:{t.id}"
            out[ref] = SourceLink(ref, "task", f"/task/{t.id}", t.created_at)
    if wanted["event"]:
        for e in db.execute(
            select(CalendarEvent.id, CalendarEvent.created_at).where(
                CalendarEvent.owner_id == owner_id,
                CalendarEvent.id.in_(wanted["event"]),
            )
        ):
            ref = f"event:{e.id}"
            out[ref] = SourceLink(ref, "event", f"/calendar#event-{e.id}", e.created_at)
    return out


def resolve(db: Session, owner_id: uuid.UUID, ref: str) -> SourceLink | None:
    """One ref's link, or None when it isn't the owner's."""
    return resolve_many(db, owner_id, [ref]).get(ref)
