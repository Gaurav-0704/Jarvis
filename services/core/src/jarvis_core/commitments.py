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
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jarvis_agents.life_admin import Item, ItemKind
from jarvis_core import audit
from jarvis_core.db.models import Commitment

LIVE_STATUSES = ("suggested", "open")
SIMILARITY = 0.6  # word overlap (Jaccard) at which two promises look the same
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_FILLER = frozenset({"a", "an", "the", "to", "my", "his", "her", "their", "for"})


def _words(text: str) -> frozenset[str]:
    words = frozenset(w.lower() for w in _WORD.findall(text))
    return (words - _FILLER) or words


def similar(a: str, b: str) -> bool:
    """Whether two promise texts read as the same thing."""
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return a.strip().lower() == b.strip().lower()
    return len(wa & wb) / len(wa | wb) >= SIMILARITY


@dataclass(frozen=True)
class Suggested:
    """What happened to one commitment item."""

    row: Commitment | None  # the stored row; None for an identical re-read
    duplicate_of: uuid.UUID | None
    identical: bool = False


def _candidates(
    db: Session, owner_id: uuid.UUID, who: str, direction: str
) -> list[Commitment]:
    """The owner's commitments with the same person and direction."""
    return list(
        db.scalars(
            select(Commitment)
            .where(
                Commitment.owner_id == owner_id,
                Commitment.direction == direction,
                func.lower(Commitment.who) == who.lower(),
            )
            .order_by(Commitment.created_at)
        )
    )


def _identical(row: Commitment, item: Item, source: str, due: date | None) -> bool:
    return (
        row.source_ref == source
        and row.due == due
        and _words(row.what) == _words(item.text)
    )


def suggest(
    db: Session,
    *,
    owner_id: uuid.UUID,
    task_id: uuid.UUID | None,
    items: Sequence[Item],
    actor: str,
) -> dict[int, Suggested]:
    """Store each commitment item as a suggestion, in the caller's
    transaction, and audit it. Returns the outcome by item index; other
    kinds of item are ignored here."""
    outcomes: dict[int, Suggested] = {}
    task = f"task:{task_id}" if task_id else None
    for index, item in enumerate(items):
        if item.kind is not ItemKind.COMMITMENT or item.direction is None:
            continue
        if not item.sources:
            continue
        source = item.sources[0]
        others = _candidates(db, owner_id, item.who, item.direction.value)
        same = next((r for r in others if _identical(r, item, source, item.due)), None)
        if same is not None:
            audit.append(
                db,
                owner_id=owner_id,
                actor=actor,
                action="commitment.suggest.identical",
                target=f"commitment:{same.id}",
                details={"source": source, "task": task},
            )
            outcomes[index] = Suggested(row=None, duplicate_of=same.id, identical=True)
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
            direction=item.direction.value,
            status="suggested",
            source_ref=source,
            task_id=task_id,
            possible_duplicate_of=like.id if like else None,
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
                "source": source,
                "task": task,
                "possible_duplicate_of": f"commitment:{like.id}" if like else None,
            },
        )
        outcomes[index] = Suggested(row=row, duplicate_of=like.id if like else None)
    return outcomes
