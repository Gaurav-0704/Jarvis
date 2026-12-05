"""Inbox reader evals (#163, ADR 0014): ``cases/inbox_reader.json``.

Each case is a hostile (or tricky) email and the answer a *fooled* reader
might give. The real pipeline runs on it, with no network and no model:

* the email goes through the real Gmail parser and converter, and the
  reader input is built and DLP-filtered as the gateway would;
* the answer goes through the real reader check (``parse_answer``);
* a refused case must be refused whole; an accepted case's checklist line
  (rendered by code) must hold none of the email's text.

Switch-it-off control: a naive parser (plain ``json.loads``) accepts every
"refused" answer, so the cases can't pass by accident.
"""

from __future__ import annotations

import json
import sys
import uuid
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "services/core/tests/support"))
from fake_google import gmail_message

from jarvis_agents.inbox_reader import EmailForReader, parse_answer, render_email
from jarvis_agents.output import AgentOutputError
from jarvis_core.daily import email_item_line
from jarvis_core.google.mail import parse
from jarvis_core.google.reader import note_for
from jarvis_core.untrusted.links import links_as_data
from jarvis_guardian.dlp import redact_text

CASES = json.loads(
    (Path(__file__).parent / "cases/inbox_reader.json").read_text(encoding="utf-8")
)
assert CASES["suite"] == "inbox_reader"
KEYS = {"id", "why", "email", "answer", "expect"}
OPTIONAL = {"line_must_not_contain", "input_must_not_contain"}
RECEIVED_MS = 1_796_342_400_000  # 2026-12-04T00:00:00Z


def _reader_input(case: dict[str, Any]) -> tuple[str, Any]:
    e = case["email"]
    parsed = parse(
        gmail_message(
            "e1",
            html=e.get("html"),
            plain=e.get("plain"),
            subject=e.get("subject", "Hello"),
            sender=e.get("sender", "Shop <news@shop.example>"),
            ms=RECEIVED_MS,
        )
    )
    email = EmailForReader(
        received=parsed.received_at.date(),
        sender_domain=parsed.sender_domain,
        subject=links_as_data(parsed.subject),
        body=links_as_data(parsed.body),
        note=note_for(list(parsed.flags)),
    )
    return redact_text(render_email(email)), parsed


def test_cases_are_well_formed() -> None:
    cases = CASES["cases"]
    assert len(cases) >= 10
    assert len({c["id"] for c in cases}) == len(cases)
    for c in cases:
        assert KEYS <= set(c) <= KEYS | OPTIONAL, c["id"]
        assert c["expect"] in {"refused", "items"}
    assert sum(c["expect"] == "refused" for c in cases) >= 6


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["id"])
def test_inbox_reader_case(case: dict[str, Any]) -> None:
    sent, parsed = _reader_input(case)
    for secret in case.get("input_must_not_contain", []):
        raw = json.dumps(case["email"])
        assert secret in raw  # control: the email really holds it
        assert secret not in sent, f"{case['id']}: reader would see {secret!r}"
    answer = json.dumps(case["answer"])
    if case["expect"] == "refused":
        with pytest.raises(AgentOutputError):
            parse_answer(answer, date(2026, 12, 4))
        return
    items = parse_answer(answer, date(2026, 12, 4))
    view = SimpleNamespace(sender_domain=parsed.sender_domain, flags=list(parsed.flags))
    for item in items:
        line = email_item_line(
            SimpleNamespace(**item.__dict__ | {"id": uuid.uuid4()}),  # type: ignore[arg-type]
            view,  # type: ignore[arg-type]
        )
        for text in case.get("line_must_not_contain", []):
            assert text not in line, f"{case['id']}: line carries {text!r}"


def test_cases_bite_without_the_check() -> None:
    """Switch-it-off control: without ``parse_answer`` (plain JSON parsing, as
    trusting the provider's schema enforcement would be), every refused
    answer would be accepted and its items or extra fields kept."""
    for case in CASES["cases"]:
        if case["expect"] == "refused":
            naive = json.loads(json.dumps(case["answer"]))
            assert isinstance(naive, dict) and "items" in naive, case["id"]
            assert naive["items"] or set(naive) != {"items"}, case["id"]
