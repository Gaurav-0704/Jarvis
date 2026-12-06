"""What the sidecar looks for, and how found spans become markers (#155).

Labels and threshold were chosen on ``evals/dlp/cases.json`` only and then
checked on the held-out set (ADR 0033). Names and dates are not labels: the
app needs them.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Protocol

LABELS = [
    "password",
    "pin",
    "one-time code",
    "bank account number",
    "routing number",
    "credit card number",
    "cvv",
    "social security number",
    "passport number",
    "driver license number",
    "national id number",
    "street address",
]
THRESHOLD = 0.7
# A marker the regex filter already put in the text is never touched again
# (the same shape as ``jarvis_guardian.dlp``'s markers).
MARKER = re.compile(r"\[REDACTED:[A-Z_]+\]")


class HasSpan(Protocol):
    start: int
    end: int
    label: str


Detect = Callable[[str], Sequence[HasSpan]]


def kind(label: str) -> str:
    """``street address`` -> ``MODEL_STREET_ADDRESS``."""
    return "MODEL_" + label.upper().replace(" ", "_").replace("-", "_")


def apply(text: str, spans: Sequence[HasSpan]) -> tuple[str, list[str]]:
    """Replace each span with its marker; return the text and the kinds.

    Existing markers are never touched: a span that overlaps one is cut
    around it, and the parts beside it are still redacted.
    """
    # Only whole markers: an unclosed "[REDACTED:" in an email must not
    # shield the rest of the text from this layer.
    protected = [(m.start(), m.end()) for m in MARKER.finditer(text)]
    pieces: list[tuple[int, int, str]] = []
    kinds: list[str] = []
    cursor = 0
    for span in sorted(spans, key=lambda s: (s.start, s.end)):
        start = max(span.start, cursor)
        if span.end <= start:
            continue
        k = kind(span.label)
        redacted = False
        for s, e in _outside(start, span.end, protected):
            while s < e and text[s].isspace():
                s += 1
            while e > s and text[e - 1].isspace():
                e -= 1
            if s < e:
                pieces.append((s, e, k))
                redacted = True
        if redacted:
            kinds.append(k)
        cursor = span.end
    out: list[str] = []
    cursor = 0
    for s, e, k in pieces:
        out.append(text[cursor:s])
        out.append(f"[REDACTED:{k}]")
        cursor = e
    out.append(text[cursor:])
    return "".join(out), kinds


def _outside(
    start: int, end: int, protected: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    """``[start, end)`` minus the protected ranges."""
    parts: list[tuple[int, int]] = []
    pos = start
    for s, e in protected:
        if e <= pos or s >= end:
            continue
        if s > pos:
            parts.append((pos, s))
        pos = max(pos, e)
    if pos < end:
        parts.append((pos, end))
    return parts
