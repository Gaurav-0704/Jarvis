"""Scope guard (#58, CLAUDE.md rule 4): agents do only what was asked.

A task's scope is fixed when it starts: the owner's request in words
(the task's ``scope``), the item kinds it covers (``scope_kinds``) and the people
it is about (``scope_people``). Code checks every department item against
it before anything is verified, shown or stored:

* ``kind_not_in_scope``: an item of a kind the request didn't ask for (a
  commitment slipped into "remind me to buy Maya's gift");
* ``person_not_in_scope``: an item about someone the request isn't about.

Items outside the scope are **held back, not silently dropped**: each one
is written to the audit log (index, kind and reason; no text), kept
(sealed) in ``held_items``, and the owner's reply says how many were held
back. The owner can review them and release or dismiss each one
(:func:`release`, :func:`dismiss`); nothing releases them automatically.
Proposals (outbound actions, from Phase 3) are checked with
:func:`allows_action`; Phase 2 scopes allow none.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy.orm import Session

from jarvis_agents.life_admin import Direction, Item, ItemKind
from jarvis_core import audit, commitments, people
from jarvis_core.db.models import Commitment, HeldItem, Message, PersonFact, Task
from jarvis_core.db.sealed import normalise_name
from jarvis_guardian.dlp import Ref

ALL_KINDS = frozenset(k.value for k in ItemKind)


@dataclass(frozen=True)
class Scope:
    """What a task may produce."""

    kinds: frozenset[str]
    people: tuple[str, ...] = ()
    actions: frozenset[str] = frozenset()  # no outbound actions in Phase 2

    @classmethod
    def of(cls, task: Task) -> Scope:
        """The task's fixed scope. A task made by hand (no structured
        scope) allows every kind of suggestion, and still no actions."""
        kinds = frozenset(task.scope_kinds or ()) or ALL_KINDS
        people = tuple(p for p in (task.scope_people or "").splitlines() if p.strip())
        return cls(kinds=kinds & ALL_KINDS, people=people)


@dataclass(frozen=True)
class Blocked:
    """An item held back: its position (1-based), kind and why."""

    item: int
    kind: str
    reason: str


def in_scope_person(who: str, scoped: str) -> bool:
    """Whether ``who`` is the person the scope names (#64 review, finding 11).

    The full name must match (case and spacing aside). A one-word scope
    ("Maya") also matches a fuller name with that first name ("Maya Rao"),
    because the owner often names people by first name. Nothing looser:
    a scope of "Maya Rao" doesn't match "Rao" or "Maya Smith" or just
    "Maya"; such items are held back for the owner to decide.
    """
    w, p = normalise_name(who).split(), normalise_name(scoped).split()
    if not w or not p:
        return False
    return w == p or (len(p) == 1 and w[0] == p[0])


def check_items(
    scope: Scope, items: Sequence[Item]
) -> tuple[list[Item], list[Blocked]]:
    """Split ``items`` into those inside the scope and those held back."""
    kept: list[Item] = []
    blocked: list[Blocked] = []
    for index, item in enumerate(items, start=1):
        if item.kind.value not in scope.kinds:
            blocked.append(Blocked(index, item.kind.value, "kind_not_in_scope"))
        elif (
            scope.people
            and item.who
            and not any(in_scope_person(item.who, p) for p in scope.people)
        ):
            blocked.append(Blocked(index, item.kind.value, "person_not_in_scope"))
        else:
            kept.append(item)
    return kept, blocked


def allows_action(scope: Scope, action: str) -> bool:
    """Whether a proposal for ``action`` is inside the scope (rule 4).
    Phase 2 scopes allow no actions, so every proposal is out of scope."""
    return action in scope.actions


def revision_note(scope: Scope, blocked: Sequence[Blocked]) -> str:
    """Notes for the department when everything it produced was outside the
    scope."""
    allowed = ", ".join(sorted(scope.kinds))
    lines = [
        f"Item {b.item} is outside what the owner asked for "
        f"({b.reason.replace('_', ' ')})."
        for b in blocked
    ]
    return "\n".join([*lines, f"Only suggest these kinds: {allowed}."])


# --- held items --------------------------------------------------------------


def item_to_json(item: Item) -> str:
    """An item as JSON (stored sealed)."""
    return json.dumps(
        {
            "kind": item.kind.value,
            "text": item.text,
            "due": item.due.isoformat() if item.due else None,
            "sources": list(item.sources),
            "who": item.who,
            "direction": item.direction.value if item.direction else None,
            "month_day": list(item.month_day) if item.month_day else None,
        },
        ensure_ascii=False,
    )


def item_from_json(raw: str) -> Item:
    """The item back from :func:`item_to_json`."""
    data = json.loads(raw)
    md = data.get("month_day")
    return Item(
        kind=ItemKind(data["kind"]),
        text=data["text"],
        due=date.fromisoformat(data["due"]) if data.get("due") else None,
        sources=tuple(data["sources"]),
        who=data.get("who") or "",
        direction=Direction(data["direction"]) if data.get("direction") else None,
        month_day=(md[0], md[1]) if md else None,
    )


def hold(
    db: Session,
    *,
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    round_no: int,
    items: Sequence[Item],
    blocked: Sequence[Blocked],
) -> list[HeldItem]:
    """Keep the held-back items for the owner to review (caller's
    transaction)."""
    rows = [
        HeldItem(
            owner_id=owner_id,
            task_id=task_id,
            round=round_no,
            kind=b.kind,
            reason=b.reason,
            item=item_to_json(items[b.item - 1]),
        )
        for b in blocked
    ]
    db.add_all(rows)
    db.flush()
    return rows


class HeldItemError(ValueError):
    """The held item can't change: already released or dismissed."""


RELEASED_NOTE = "Added at your request (it was outside the original request):"


def release(
    db: Session, row: HeldItem, *, actor: str, now: datetime
) -> uuid.UUID | None:
    """The owner releases a held item. A commitment becomes an open
    commitment and a want or date an accepted fact (the owner has just
    accepted it); any kind is noted in the task's thread. Audited. Returns
    the stored record's id, if one was made."""
    if row.status != "held":
        raise HeldItemError(row.status)
    item = item_from_json(row.item)
    record_id: uuid.UUID | None = None
    if commitments.direction_of(item) is not None:  # commitments, reminders (#74)
        (made,) = commitments.suggest(
            db, owner_id=row.owner_id, task_id=row.task_id, items=[item], actor=actor
        ).values()
        record_id = made.stored_id or made.duplicate_of
        if made.stored_id is not None:
            stored = db.get(Commitment, made.stored_id)
            if stored is not None:
                stored.status = "open"
                people.mark_known(db, stored.person_id)
    elif item.kind in (ItemKind.WANT, ItemKind.DATE):
        (made,) = people.suggest_facts(
            db, owner_id=row.owner_id, task_id=row.task_id, items=[item], actor=actor
        ).values()
        record_id = made.stored_id or made.duplicate_of
        if made.stored_id is not None:
            fact = db.get(PersonFact, made.stored_id)
            if fact is not None:
                fact.status = "accepted"
                people.mark_known(db, fact.person_id)
    who = f" ({item.who})" if item.who else ""
    when = f" (by {item.due_text})" if item.due_text else ""
    db.add(
        Message(
            owner_id=row.owner_id,
            task_id=row.task_id,
            role="system",
            body=f"{RELEASED_NOTE}\n- {item.kind.value.capitalize()}: "
            f"{item.text}{who}{when}",
            created_at=now,
        )
    )
    row.status = "released"
    row.decided_at = now
    db.flush()
    audit.append(
        db,
        owner_id=row.owner_id,
        actor=actor,
        action="scope.release",
        target=Ref.of("held", row.id),
        details={
            "task": Ref.of("task", row.task_id),
            "kind": row.kind,
            "reason": row.reason,
            "record": _record_ref(item, record_id),
        },
    )
    return record_id


def _record_ref(item: Item, record_id: uuid.UUID | None) -> Ref | None:
    if record_id is None:
        return None
    kind = "commitment" if item.kind is ItemKind.COMMITMENT else "fact"
    return Ref.of(kind, record_id)


def dismiss(db: Session, row: HeldItem, *, actor: str, now: datetime) -> None:
    """The owner dismisses a held item. Audited."""
    if row.status != "held":
        raise HeldItemError(row.status)
    row.status = "dismissed"
    row.decided_at = now
    db.flush()
    audit.append(
        db,
        owner_id=row.owner_id,
        actor=actor,
        action="scope.dismiss",
        target=Ref.of("held", row.id),
        details={"task": Ref.of("task", row.task_id), "kind": row.kind},
    )
