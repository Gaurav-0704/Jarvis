"""Separate quoted reply text from what the sender wrote (#66).

A reply email usually carries earlier messages: lines starting with ``>``,
an "On <date>, <name> wrote:" block, an Outlook "-----Original Message-----"
or "From: / Sent:" header block, or a forwarded message. That quoted text is
whatever the sender chose to paste: it can be edited or invented, including
words the owner supposedly wrote. So code splits it off and it is labelled
quoted and unverified wherever an agent or the verifier sees it.

The HTML converter (``jarvis_core.untrusted.visible_text``) turns
``<blockquote>`` and Gmail/Outlook quote containers into ``>`` lines first,
so this works on visible text from either part of an email.

This is a labelling aid, not the security boundary: an owner's commitment
can only cite the owner's own messages (:func:`jarvis_verify.desk.l1`), so
a quote the splitter misses still can't become the owner's promise.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# "On Mon, Dec 1, 2026 at 9:14 AM Sam <sam@x> wrote:" and translations.
# The attribution may wrap onto a second line.
_ATTRIBUTION = re.compile(
    r"^\s*(?:"
    r"on\b.{0,300}\bwrote\s*:"
    r"|le\b.{0,300}\ba\s+[ée]crit\s*:"
    r"|am\b.{0,300}\bschrieb\b.{0,100}:"
    r"|el\b.{0,300}\bescribi[óo]\s*:"
    r"|il\b.{0,300}\bha\s+scritto\s*:"
    r"|op\b.{0,300}\bschreef\b.{0,100}:"
    r")\s*$",
    re.IGNORECASE,
)
_SEPARATOR = re.compile(
    r"^\s*(?:-{2,}\s*original message\s*-{2,}"
    r"|-{2,}\s*forwarded message\s*-{2,}"
    r"|begin forwarded message\s*:"
    r"|_{10,})\s*$",
    re.IGNORECASE,
)
_HEADER = re.compile(r"^\s*(from|sent|date|to|cc|subject)\s*:", re.IGNORECASE)
_QUOTE_LINE = re.compile(r"^\s*>")


@dataclass(frozen=True)
class Split:
    """``own``: what the sender wrote in this message. ``quoted``: earlier
    or forwarded text the sender included (unverified)."""

    own: str
    quoted: str


def _header_block(lines: list[str], i: int) -> bool:
    """An Outlook-style "From: ... Sent: ... Subject:" block starts at i."""
    if not re.match(r"^\s*from\s*:", lines[i], re.IGNORECASE):
        return False
    names = {
        m.group(1).lower()
        for line in lines[i : i + 6]
        if (m := _HEADER.match(line)) is not None
    }
    return len(names) >= 3


def split(text: str) -> Split:
    """Split ``text`` into the sender's own lines and quoted lines.

    Everything from the first attribution line, separator or header block
    to the end is quoted (replies written below a quote are rare, and
    calling them quoted only lowers trust); ``>`` lines anywhere are quoted.
    """
    lines = text.split("\n")
    own: list[str] = []
    quoted: list[str] = []
    rest = False
    for i, line in enumerate(lines):
        if not rest:
            pair = line + " " + lines[i + 1] if i + 1 < len(lines) else line
            rest = bool(
                _SEPARATOR.match(line)
                or _ATTRIBUTION.match(line)
                or (
                    re.match(r"^\s*on\b", line, re.IGNORECASE)
                    and not line.rstrip().endswith(":")
                    and _ATTRIBUTION.match(pair)
                )
                or _header_block(lines, i)
            )
        if rest or _QUOTE_LINE.match(line):
            quoted.append(re.sub(r"^\s*(?:>\s?)+", "", line))
        else:
            own.append(line)
    return Split("\n".join(own).strip(), "\n".join(quoted).strip())
