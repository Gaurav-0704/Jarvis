"""Remove characters that change how text looks or hide text in it (#440).

Text from outside (a paired assistant's message, for now) can carry
characters a person doesn't see but a model or a renderer acts on:

- bidi controls, which reorder what is shown (Trojan Source; the "Bad
  Characters" swaps, arXiv:2106.09898);
- zero-width and other format characters (category ``Cf``), including the
  Unicode tag block (U+E0000-U+E007F) used to smuggle hidden ASCII
  instructions, and the invisible math operators (U+2061-U+2064) used by
  "sneaky bits";
- variation selectors (U+FE00-U+FE0F, U+E0100-U+E01EF), which can carry a
  hidden byte each;
- control characters (``Cc``) other than newline and tab, such as backspace
  and delete, which can make shown text differ from stored text;
- private-use (``Co``) and lone surrogate (``Cs``) code points.

All of them are removed, with ``unicodedata`` and no lists to keep up to
date beyond the variation selectors. The cost: emoji built with a zero-width
joiner show as their parts, and the emoji presentation selector is dropped.
Unassigned code points (``Cn``) are kept, so a newer emoji than this
Python's Unicode data isn't lost.
"""

from __future__ import annotations

import unicodedata

KEEP_CONTROLS = frozenset("\n\t")
DROP_CATEGORIES = frozenset({"Cf", "Cc", "Co", "Cs"})


def _is_variation_selector(ch: str) -> bool:
    code = ord(ch)
    return 0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF


def hidden(ch: str) -> bool:
    """Whether ``ch`` is one of the characters :func:`strip_invisible` drops."""
    if ch in KEEP_CONTROLS:
        return False
    return unicodedata.category(ch) in DROP_CATEGORIES or _is_variation_selector(ch)


def strip_invisible(text: str) -> tuple[str, int]:
    """``text`` without hidden characters, and how many were removed."""
    kept = [ch for ch in text if not hidden(ch)]
    return "".join(kept), len(text) - len(kept)
