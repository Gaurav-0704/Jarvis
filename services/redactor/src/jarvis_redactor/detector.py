"""What the sidecar looks for, and how found spans become markers (#155).

Labels and threshold were chosen on ``evals/dlp/cases.json`` only and then
checked on the held-out set (ADR 0033). Names and dates are not labels: the
app needs them.
"""

from __future__ import annotations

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
# A marker the regex filter already put in the text is never touched again.
MARKER_PREFIX = "[REDACTED:"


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

    Spans that overlap an existing ``[REDACTED:...]`` marker are skipped, so
    a second pass never mangles the first layer's markers.
    """
    protected = []
    pos = text.find(MARKER_PREFIX)
    while pos != -1:
        close = text.find("]", pos)
        protected.append((pos, close + 1 if close != -1 else len(text)))
        pos = text.find(MARKER_PREFIX, pos + 1)
    out: list[str] = []
    kinds: list[str] = []
    cursor = 0
    for span in sorted(spans, key=lambda s: (s.start, s.end)):
        if span.start < cursor or span.end <= span.start:
            continue
        if any(span.start < e and s < span.end for s, e in protected):
            continue
        out.append(text[cursor : span.start])
        k = kind(span.label)
        out.append(f"[REDACTED:{k}]")
        kinds.append(k)
        cursor = span.end
    out.append(text[cursor:])
    return "".join(out), kinds
