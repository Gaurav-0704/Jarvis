"""Commitments (#52): turning reviewed agent results into suggestions.

Only service code writes commitments. A Life Admin result that passed the
CEO's review (L3) may contain commitment items; each becomes a
``suggested`` row citing the owner message it came from. A suggestion
counts for nothing until the owner accepts it through the API
(:mod:`jarvis_core.api.commitments`).

Captures (#54) go through the same path: same items, same function.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jarvis_agents.life_admin import Item, ItemKind
from jarvis_core import audit
from jarvis_core.db.models import Commitment

LIVE_STATUSES = ("suggested", "open")


def _same(db: Session, owner_id: uuid.UUID, item: Item) -> bool:
    """Whether a live commitment already says the same thing (so a second
    pass, or the owner repeating themselves, doesn't duplicate it)."""
    direction = item.direction.value if item.direction else ""
    return (
        db.scalar(
            select(Commitment.id)
            .where(
                Commitment.owner_id == owner_id,
                Commitment.status.in_(LIVE_STATUSES),
                Commitment.direction == direction,
                func.lower(Commitment.who) == item.who.lower(),
                func.lower(Commitment.what) == item.text.lower(),
                Commitment.due.is_(None)
                if item.due is None
                else Commitment.due == item.due,
            )
            .limit(1)
        )
        is not None
    )


def suggest(
    db: Session,
    *,
    owner_id: uuid.UUID,
    task_id: uuid.UUID | None,
    items: Iterable[Item],
    actor: str,
) -> list[Commitment]:
    """Store each commitment item as a suggestion, in the caller's
    transaction, and audit it. Other kinds of item are ignored here."""
    made: list[Commitment] = []
    for item in items:
        if item.kind is not ItemKind.COMMITMENT or item.direction is None:
            continue
        if not item.sources or _same(db, owner_id, item):
            continue
        row = Commitment(
            owner_id=owner_id,
            who=item.who,
            what=item.text,
            due=item.due,
            direction=item.direction.value,
            status="suggested",
            source_ref=item.sources[0],
            task_id=task_id,
        )
        db.add(row)
        db.flush()
        audit.append(
            db,
            owner_id=owner_id,
            actor=actor,
            action="commitment.suggest",
            target=f"commitment:{row.id}",
            details={
                "source": row.source_ref,
                "task": f"task:{task_id}" if task_id else None,
            },
        )
        made.append(row)
    return made
