"""People cards (#53): one card per person, facts suggested until accepted.

Only service code writes these. A reviewed Life Admin result (L3) may name
people: a ``want`` or ``date`` item becomes a ``suggested`` fact on that
person's card, citing the owner message it came from; a commitment is
linked to the card too (:mod:`jarvis_core.commitments`). A person first
named by an agent is a ``suggested`` card until the owner creates it,
accepts one of its facts, or accepts a commitment with them.

Duplicates follow the commitment rule: a similar live fact is stored with
``possible_duplicate_of`` and shown to the owner; only an identical re-read
of the same source message isn't stored twice (audited, marked).

Third-party data stays here: no export endpoint, no text in logs or audit
details (ids and field names only), and the owner can delete a card.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from jarvis_agents.life_admin import Item, ItemKind
from jarvis_core import audit
from jarvis_core.db import sealed
from jarvis_core.db.models import Person, PersonFact
from jarvis_core.suggestions import Suggested, same_words, similar
from jarvis_guardian.dlp import Ref

LIVE_FACTS = ("suggested", "accepted")
FACT_KINDS = {ItemKind.WANT: "want", ItemKind.DATE: "date"}


def find_person(db: Session, owner_id: uuid.UUID, name: str) -> Person | None:
    """The owner's card for ``name``, matched by keyed name hash under any
    name-hash key (so cards are found during a key rotation)."""
    return db.scalars(
        select(Person).where(
            Person.owner_id == owner_id,
            Person.name_hash.in_(sealed.name_hashes(owner_id, name)),
        )
    ).first()


def person_for(
    db: Session, owner_id: uuid.UUID, name: str, *, known: bool = False
) -> Person:
    """The owner's card for ``name``, created (``suggested``) if missing.
    ``known`` marks it known (the owner confirmed this person)."""
    clean = " ".join(name.split())
    person = find_person(db, owner_id, clean)
    if person is None:
        try:
            with db.begin_nested():
                person = Person(
                    owner_id=owner_id,
                    name=clean,
                    name_hash=sealed.name_hash(owner_id, clean),
                    status="known" if known else "suggested",
                )
                db.add(person)
                db.flush()
        except IntegrityError:
            person = find_person(db, owner_id, clean)  # created concurrently
            if person is None:
                raise
    if known and person.status != "known":
        mark_known(db, person.id)
        db.refresh(person)
    return person


def mark_known(db: Session, person_id: uuid.UUID | None) -> None:
    """The owner confirmed this person (accepted something about them)."""
    if person_id is None:
        return
    db.execute(
        update(Person)
        .where(Person.id == person_id, Person.status == "suggested")
        .values(status="known")
    )


def _date_parts(item: Item) -> tuple[int | None, int | None, int | None]:
    if item.due is not None:
        return item.due.month, item.due.day, item.due.year
    if item.month_day is not None:
        return item.month_day[0], item.month_day[1], None
    return None, None, None


def suggest_facts(
    db: Session,
    *,
    owner_id: uuid.UUID,
    task_id: uuid.UUID | None,
    items: Sequence[Item],
    actor: str,
) -> dict[int, Suggested]:
    """Store each ``want``/``date`` item as a suggested fact on its
    person's card, in the caller's transaction, and audit it. Returns the
    outcome by item index."""
    outcomes: dict[int, Suggested] = {}
    task = Ref.of("task", task_id) if task_id else None
    for index, item in enumerate(items):
        kind = FACT_KINDS.get(item.kind)
        if kind is None or not item.who or not item.sources:
            continue
        source = item.sources[0]
        month, day, year = _date_parts(item)
        person = person_for(db, owner_id, item.who)
        others = list(
            db.scalars(
                select(PersonFact)
                .where(
                    PersonFact.owner_id == owner_id,
                    PersonFact.person_id == person.id,
                    PersonFact.kind == kind,
                )
                .order_by(PersonFact.created_at)
            )
        )
        same = next(
            (
                f
                for f in others
                if f.source_ref == source
                and (f.month, f.day, f.year) == (month, day, year)
                and same_words(f.text, item.text)
            ),
            None,
        )
        if same is not None:
            audit.append(
                db,
                owner_id=owner_id,
                actor=actor,
                action="person.fact.suggest.identical",
                target=Ref.of("fact", same.id),
                details={"source": Ref(source), "task": task},
            )
            outcomes[index] = Suggested(None, duplicate_of=same.id, identical=True)
            continue
        like = next(
            (
                f
                for f in others
                if f.status in LIVE_FACTS
                and (
                    similar(f.text, item.text)
                    if kind == "want"
                    else (f.month, f.day) == (month, day) or similar(f.text, item.text)
                )
            ),
            None,
        )
        fact = PersonFact(
            owner_id=owner_id,
            person_id=person.id,
            kind=kind,
            text=item.text,
            month=month,
            day=day,
            year=year,
            status="suggested",
            source_ref=source,
            task_id=task_id,
            possible_duplicate_of=like.id if like else None,
        )
        db.add(fact)
        db.flush()
        audit.append(
            db,
            owner_id=owner_id,
            actor=actor,
            action="person.fact.suggest",
            target=Ref.of("fact", fact.id),
            details={
                "person": Ref.of("person", person.id),
                "kind": kind,
                "source": Ref(source),
                "task": task,
                "possible_duplicate_of": Ref.of("fact", like.id) if like else None,
            },
        )
        outcomes[index] = Suggested(fact.id, duplicate_of=like.id if like else None)
    return outcomes
