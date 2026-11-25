"""Shared rules for agent suggestions (commitments #52, people facts #53).

Duplicates are shown, never silently dropped: a similar live record is
linked with ``possible_duplicate_of`` for the owner to decide. Only an
identical re-read (same item from the same source message, which a later
pass reads again) isn't stored twice; it's audited and marked instead.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

SIMILARITY = 0.6  # word overlap (Jaccard) at which two texts look the same
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_FILLER = frozenset({"a", "an", "the", "to", "my", "his", "her", "their", "for"})


def words(text: str) -> frozenset[str]:
    """The meaningful words of ``text``, case-folded."""
    found = frozenset(w.casefold() for w in _WORD.findall(text))
    return (found - _FILLER) or found


def same_words(a: str, b: str) -> bool:
    """Whether two texts say the same thing word for word."""
    return words(a) == words(b)


def similar(a: str, b: str) -> bool:
    """Whether two texts read as the same thing."""
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return a.strip().casefold() == b.strip().casefold()
    return len(wa & wb) / len(wa | wb) >= SIMILARITY


@dataclass(frozen=True)
class Suggested:
    """What happened to one suggested item."""

    stored_id: uuid.UUID | None  # None for an identical re-read
    duplicate_of: uuid.UUID | None
    identical: bool = False
