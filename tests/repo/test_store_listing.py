"""Store listing text fits the stores' limits and keeps the name rules (#266).

Each field in docs/native/store-listing.md is a ``### <label> (max N)``
heading followed by a ``text`` code block.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LISTING = ROOT / "docs/native/store-listing.md"

FIELD = re.compile(
    r"^### (?P<label>.+?) \(max (?P<max>\d+)\)\n```text\n(?P<text>.*?)\n```",
    re.M | re.S,
)


def _fields() -> dict[str, tuple[int, str]]:
    text = LISTING.read_text(encoding="utf-8")
    return {m["label"]: (int(m["max"]), m["text"]) for m in FIELD.finditer(text)}


def test_every_field_is_found() -> None:
    assert set(_fields()) == {
        "App name",
        "Subtitle, App Store",
        "Short description, Google Play",
        "Keywords, App Store",
        "Promotional text, App Store",
        "Description",
    }


def test_fields_fit_the_store_limits() -> None:
    too_long = {
        label: len(text)
        for label, (limit, text) in _fields().items()
        if len(text) > limit
    }
    assert too_long == {}


def test_the_name_avoids_the_trademark_and_the_assistant_name() -> None:
    """D7: no "Jarvis" in a store field; the assistant's name is a user setting."""
    for label, (_, text) in _fields().items():
        assert "jarvis" not in text.lower(), label


def test_keywords_are_a_comma_list_without_spaces_around_commas() -> None:
    _, keywords = _fields()["Keywords, App Store"]
    assert all(k == k.strip() and k for k in keywords.split(","))


def test_nothing_promises_sending_email() -> None:
    """Gmail is read + drafts only (CLAUDE.md rule 3)."""
    _, description = _fields()["Description"]
    assert "can't send email" in description
