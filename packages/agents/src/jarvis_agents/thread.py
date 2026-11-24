"""A task thread as agents see it: messages tagged with their ids.

The ids let a department cite where each item came from (rule 6), and let
code check that every cited id is a real owner message in this thread.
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


def owner_sources(thread: Sequence[ThreadMessage]) -> frozenset[str]:
    """Ids an item may cite: the owner's own messages that were sent."""
    return frozenset(m.source_id for m in recent(thread) if m.role == "user")


def render(thread: Sequence[ThreadMessage]) -> str:
    """The thread as one data block."""
    who = {"user": "owner", "assistant": "assistant"}
    lines = [f"[{m.source_id}] {who[m.role]}: {m.text}" for m in recent(thread)]
    return quote("thread", "\n".join(lines))
