"""Scope guard (#58, CLAUDE.md rule 4): agents do only what was asked.

A task's scope is fixed when it starts: the owner's request in words
(the task's ``scope``), the item kinds it covers (``scope_kinds``) and the people
it is about (``scope_people``). Code checks every department item against
it before anything is verified, shown or stored:

* ``kind_not_in_scope``: an item of a kind the request didn't ask for (a
  commitment slipped into "remind me to buy Maya's gift");
* ``person_not_in_scope``: an item about someone the request isn't about.

Items outside the scope are **held back, not silently dropped**: each one
is written to the audit log (index, kind and reason; no text), and the
owner's reply says how many were held back. Proposals (outbound actions,
from Phase 3) are checked with :func:`allows_action`; Phase 2 scopes allow
none.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from jarvis_agents.life_admin import Item, ItemKind
from jarvis_core.db.models import Task
from jarvis_core.db.sealed import normalise_name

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


def _same_person(a: str, b: str) -> bool:
    """Same person by name words ("Maya" and "Maya Rao" match)."""
    wa, wb = set(normalise_name(a).split()), set(normalise_name(b).split())
    return bool(wa and wb and (wa <= wb or wb <= wa))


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
            and not any(_same_person(item.who, p) for p in scope.people)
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
