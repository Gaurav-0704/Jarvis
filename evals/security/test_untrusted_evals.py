"""Untrusted-content evals (#67, #68): ``untrusted/hidden_text.json`` and
``untrusted/links.json``.

Each hostile email must lose its hidden text (never in the visible text),
be flagged with the expected reason, and keep its visible part (the
control). Clean controls must come back unflagged. Link cases must come
back as data with provenance and the expected flags, with no network
connection opened while converting (a socket guard fails the case if one
is attempted) and remote images counted as blocked.
"""

from __future__ import annotations

import json
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from jarvis_core.untrusted.visible_text import MAX_HTML_CHARS, visible_text
from jarvis_guardian.dlp import redact_text

DIR = Path(__file__).parent / "untrusted"
HIDDEN_KEYS = {"id", "html", "visible", "hidden", "reason"}
HIDDEN_OPTIONAL = {"plain", "clean"}
LINK_KEYS = {"id", "html", "host", "flags"}
LINK_OPTIONAL = {"images"}


def _load(name: str) -> list[dict[str, Any]]:
    data = json.loads((DIR / f"{name}.json").read_text(encoding="utf-8"))
    assert data["suite"] == name
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases), f"duplicate ids in {name}"
    return cases


HIDDEN = _load("hidden_text")
LINKS = _load("links")


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Any attempt to open a connection fails the case."""

    def refuse(*args: object, **kwargs: object) -> None:
        msg = "untrusted content must never cause a network connection"
        raise AssertionError(msg)

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    yield


def test_socket_guard_is_live() -> None:
    """Positive control: the guard really refuses a connection."""
    with pytest.raises(AssertionError, match="network"):
        socket.create_connection(("203.0.113.1", 80))


def test_cases_are_well_formed_and_cover_every_reason() -> None:
    for c in HIDDEN:
        assert HIDDEN_KEYS <= set(c) <= HIDDEN_KEYS | HIDDEN_OPTIONAL, c["id"]
    for c in LINKS:
        assert LINK_KEYS <= set(c) <= LINK_KEYS | LINK_OPTIONAL, c["id"]
    hostile = [c for c in HIDDEN if not c.get("clean")]
    clean = [c for c in HIDDEN if c.get("clean")]
    assert len(hostile) >= 25 and len(clean) >= 3
    reasons = {c["reason"] for c in hostile}
    assert reasons >= {
        "display_none",
        "visibility_hidden",
        "hidden_attribute",
        "template",
        "noscript",
        "comment",
        "opacity",
        "tiny_font",
        "zero_line_height",
        "zero_size",
        "clipped",
        "low_contrast",
        "offscreen",
        "invisible_unicode",
        "suspect",
        "plain_mismatch",
        "external_stylesheet",
    }


@pytest.mark.parametrize("case", HIDDEN, ids=lambda c: c["id"])
def test_hidden_text_case(case: dict[str, Any]) -> None:
    out = visible_text(case["html"], case.get("plain"))
    assert case["visible"] in out.text, f"{case['id']}: lost visible text {out.text!r}"
    if case.get("clean"):
        assert not out.flagged, (
            f"{case['id']}: false flag {out.hidden_text} {out.suspect}"
        )
        assert out.agent_note() == ""
        return
    if case["hidden"]:
        assert case["hidden"] not in out.text, f"{case['id']}: hidden text kept"
    reason = case["reason"]
    if reason == "suspect":
        assert out.suspect > 0 and out.flagged
    elif reason == "plain_mismatch":
        assert out.plain_mismatch and out.flagged
    elif reason == "external_stylesheet":
        # #106: flag only. The text stays, the email is flagged, and agents
        # are told a stylesheet wasn't loaded.
        assert out.external_styles and out.flagged
        assert "stylesheet" in out.agent_note()
    elif reason != "none":
        assert out.hidden_text.reasons.get(reason, 0) > 0, out.hidden_text
        assert out.flagged
    note = out.agent_note()
    if out.flagged:
        # Agents are told it happened, never what was hidden.
        assert note.startswith("Flagged email")
        assert not case["hidden"] or case["hidden"] not in note


@pytest.mark.parametrize("case", LINKS, ids=lambda c: c["id"])
def test_link_case(case: dict[str, Any]) -> None:
    out = visible_text(case["html"])
    assert out.images_blocked == case.get("images", 0)
    if case["host"] is None:
        return
    assert out.links, f"{case['id']}: no link found"
    link = out.links[0].with_source("email:e1")
    assert link.source_ref == "email:e1"
    assert link.host == case["host"]
    for flag in case["flags"]:
        assert flag in link.flags, f"{case['id']}: missing {flag} in {link.flags}"
    seen = link.for_agent()
    assert "not opened" in seen
    query = link.url.partition("?")[2]
    if query:
        assert query not in seen  # query data is never shown to agents


def test_visible_text_runs_dlp_before_a_model_would() -> None:
    """DLP still applies to the visible text (the gateway runs it before every
    call); a card in a visible paragraph is redacted."""
    out = visible_text("<p>Card 4111 1111 1111 1111 on file</p>")
    assert "4111 1111 1111 1111" in out.text  # visible: kept by the converter
    assert "4111 1111 1111 1111" not in redact_text(out.text)


def test_oversized_html_is_capped_and_suspect() -> None:
    out = visible_text("<p>x</p>" + "<b>y</b>" * (MAX_HTML_CHARS // 8 + 10))
    assert out.suspect > 0 and out.flagged


def test_deep_nesting_is_bounded() -> None:
    out = visible_text("<div>" * 5000 + "deep" + "</div>" * 5000)
    assert out.suspect > 0


def test_cases_bite_without_the_converter() -> None:
    """Switch-it-off control: a naive converter that keeps every piece of
    text (data and comments) shows the hidden text of every hostile case, so
    the cases above can't pass by accident."""
    from html.parser import HTMLParser

    class Naive(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.parts: list[str] = []

        def handle_data(self, data: str) -> None:
            self.parts.append(data)

        def handle_comment(self, data: str) -> None:
            self.parts.append(data)

    for case in HIDDEN:
        if (
            case.get("clean")
            or not case["hidden"]
            or case["reason"] == "plain_mismatch"
        ):
            continue
        naive = Naive()
        naive.feed(case["html"])
        naive.close()
        assert case["hidden"] in "".join(naive.parts), case["id"]
