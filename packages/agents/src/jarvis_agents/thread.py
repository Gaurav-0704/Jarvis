"""A task thread as agents see it: messages tagged with short refs.

Each message is shown as ``[S1]``, ``[S2]``... and a department cites
those refs; code maps them back to the real source ids (``message:<id>``,
``capture:<id>``) and refuses any ref that isn't an owner message in this
thread (rule 6). Models never see the real ids: a UUID can look like a
card or routing number to the data-loss filter, which would redact it
before the model saw it and break the citation.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from jarvis_agents.output import quote

MAX_THREAD_MESSAGES = 40


@dataclass(frozen=True)
class ThreadMessage:
    """One stored message. ``source_id`` is like ``message:<uuid>``."""

    source_id: str
    role: Literal["user", "assistant"]
    text: str


def recent(thread: Sequence[ThreadMessage]) -> list[ThreadMessage]:
    """The messages sent to a model: the most recent ones, oldest first."""
    return list(thread)[-MAX_THREAD_MESSAGES:]


def _ref(index: int) -> str:
    return f"S{index + 1}"


def owner_refs(thread: Sequence[ThreadMessage]) -> dict[str, str]:
    """Refs an item may cite, mapped to their source ids: the owner's own
    messages that were sent."""
    return {
        _ref(i): m.source_id for i, m in enumerate(recent(thread)) if m.role == "user"
    }


def refs_of(thread: Sequence[ThreadMessage]) -> dict[str, str]:
    """Source id -> ref, for showing stored sources to a model again."""
    return {m.source_id: _ref(i) for i, m in enumerate(recent(thread))}


def render(thread: Sequence[ThreadMessage]) -> str:
    """The thread as one data block, each message tagged with its ref."""
    who = {"user": "owner", "assistant": "assistant"}
    lines = [
        f"[{_ref(i)}] {who[m.role]}: {m.text}" for i, m in enumerate(recent(thread))
    ]
    return quote("thread", "\n".join(lines))
