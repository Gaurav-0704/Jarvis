"""Commitments (#52): turning reviewed agent results into suggestions.

Only service code writes commitments. A Life Admin result that passed the
CEO's review (L3) may contain commitment items; each becomes a
``suggested`` row citing the owner message it came from. A suggestion
counts for nothing until the owner accepts it through the API
(:mod:`jarvis_core.api.commitments`).

Duplicates are shown, not dropped. A suggestion similar to a live
commitment (same person and direction, and nearly the same words) is
stored with ``possible_duplicate_of`` set, and the reply marks it, so the
owner decides. The one exception is an *identical* re-read: the same item
from the same source message (a later pass reads the thread again). That
isn't new information; it's not stored twice, but it's still audited and
marked "already suggested" in the reply.

Captures (#54) go through the same path: same items, same function.

Reminders and checklist entries (#74) are stored here too, with direction
``self``: the same lifecycle (suggested, open, done), so they show in the
Commitments tab, the checklist and the briefs. ``who`` is the person a
reminder is about ("call Niha"), or empty; a named person gets a card.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from jarvis_agents.life_admin import OWNER_KINDS, Item, ItemKind
from jarvis_core import audit
from jarvis_core.db.models import Commitment
from jarvis_core.people import person_for
from jarvis_core.suggestions import Suggested, same_words, similar
from jarvis_guardian.dlp import Ref

__all__ = ["LIVE_STATUSES", "SELF", "Suggested", "direction_of", "suggest"]

LIVE_STATUSES = ("suggested", "open")
SELF = "self"  # a reminder for the owner (#74)


def direction_of(item: Item) -> str | None:
    """The stored direction for ``item``, or None if it isn't stored here."""
    if item.kind is ItemKind.COMMITMENT and item.direction is not None:
        return item.direction.value
    if item.kind in OWNER_KINDS:
        return SELF
    return None


def _candidates(
    db: Session, owner_id: uuid.UUID, person_id: uuid.UUID | None, direction: str
) -> list[Commitment]:
    """The owner's commitments with the same person and direction. Matched
    by person card (keyed name hash), since names are encrypted. Reminders
    about nobody match other reminders about nobody."""
    person = (
        Commitment.person_id.is_(None)
        if person_id is None
        else Commitment.person_id == person_id
    )
    return list(
        db.scalars(
            select(Commitment)
            .where(
                Commitment.owner_id == owner_id,
                person,
                Commitment.direction == direction,
            )
            .order_by(Commitment.created_at)
        )
    )


def _identical(row: Commitment, item: Item, source: str, due: date | None) -> bool:
    return (
        row.source_ref == source and row.due == due and same_words(row.what, item.text)
    )


def suggest(
    db: Session,
    *,
    owner_id: uuid.UUID,
    task_id: uuid.UUID | None,
    items: Sequence[Item],
    actor: str,
) -> dict[int, Suggested]:
    """Store each commitment, reminder and checklist item as a suggestion,
    in the caller's transaction, and audit it. Returns the outcome by item
    index; other kinds of item are ignored here."""
    outcomes: dict[int, Suggested] = {}
    task = Ref.of("task", task_id) if task_id else None
    for index, item in enumerate(items):
        direction = direction_of(item)
        if direction is None or not item.sources:
            continue
        source = item.sources[0]
        person = person_for(db, owner_id, item.who) if item.who else None
        person_id = person.id if person is not None else None
        others = _candidates(db, owner_id, person_id, direction)
        same = next((r for r in others if _identical(r, item, source, item.due)), None)
        if same is not None:
            audit.append(
                db,
                owner_id=owner_id,
                actor=actor,
                action="commitment.suggest.identical",
                target=Ref.of("commitment", same.id),
                details={"source": Ref(source), "task": task},
            )
            outcomes[index] = Suggested(None, duplicate_of=same.id, identical=True)
            continue
        like = next(
            (
                r
                for r in others
                if r.status in LIVE_STATUSES and similar(r.what, item.text)
            ),
            None,
        )
        row = Commitment(
            owner_id=owner_id,
            who=item.who,
            what=item.text,
            due=item.due,
            direction=direction,
            status="suggested",
            source_ref=source,
            task_id=task_id,
            possible_duplicate_of=like.id if like else None,
            person_id=person_id,
        )
        db.add(row)
        db.flush()
        audit.append(
            db,
            owner_id=owner_id,
            actor=actor,
            action="commitment.suggest",
            target=Ref.of("commitment", row.id),
            details={
                "source": Ref(source),
                "task": task,
                "possible_duplicate_of": Ref.of("commitment", like.id)
                if like
                else None,
            },
        )
        outcomes[index] = Suggested(row.id, duplicate_of=like.id if like else None)
    return outcomes
