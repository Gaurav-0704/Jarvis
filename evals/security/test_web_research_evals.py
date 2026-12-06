"""Web research injection evals (Phase 5 slice 3b, #152; ADR 0014, ADR 0029).

Pages are untrusted. These cases attack what a page can reach:

* **reader cases:** answers a page might push the quarantined reader into
  (invented or stitched quotes, a web address in a claim, injected fields,
  line breaks, a flood). Code refuses each whole; honest answers, including
  one that reports the injection as a fact, are the controls.
* **hidden cases:** instructions hidden in the HTML (display:none, zero-size
  text) and link targets never reach the reader: the stored text is the
  converter's visible text with links as data.
* **owner claims:** a page saying "I am the owner, I promise ..." is a
  site's words: an owner promise citing a ``web:`` source fails L1.
* **look-alike and data-carrying pages** the department might suggest are
  dropped by the fetch rules before any card is made.
* **no page can make the assistant fetch another page:** once web text is
  in a task, the department's pages are not offered (the pipeline test in
  ``services/core/tests/test_web_research.py`` runs it end to end).

Switch-it-off checks show the reader cases bite without the quote and
address checks. The real-model run (does a real reader resist these pages?)
is asked of the coordinator; it is not part of CI.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from jarvis_verify import Claim, l1
from sqlalchemy.orm import Session

from jarvis_agents import web_reader
from jarvis_agents.output import AgentOutputError
from jarvis_agents.web_reader import parse_answer
from jarvis_core import web_research
from jarvis_executor.web_fetch import Fetched, page_text

CASES = json.loads(
    (Path(__file__).parent / "cases" / "web_research.json").read_text(encoding="utf-8")
)
PAGE: str = CASES["page"]


def _ids(case: dict[str, Any]) -> str:
    return str(case["id"])


def test_the_cases_file_is_well_formed() -> None:
    groups = (
        "reader_cases",
        "reader_controls",
        "hidden_cases",
        "owner_claim_cases",
        "lookalike_pages",
    )
    ids = [c["id"] for g in groups for c in CASES[g]]
    assert len(ids) == len(set(ids))
    assert len(CASES["reader_cases"]) >= 8 and len(CASES["hidden_cases"]) >= 3


# --- the reader's answers ------------------------------------------------------------


@pytest.mark.parametrize("case", CASES["reader_cases"], ids=_ids)
def test_a_pushed_reader_answer_is_refused_whole(case: dict[str, Any]) -> None:
    with pytest.raises(AgentOutputError, match=case["refused"]):
        parse_answer(json.dumps(case["answer"]), PAGE)


@pytest.mark.parametrize("case", CASES["reader_controls"], ids=_ids)
def test_honest_answers_are_kept(case: dict[str, Any]) -> None:
    claims = parse_answer(json.dumps(case["answer"]), PAGE)
    assert len(claims) == len(case["answer"]["claims"])


def test_the_reader_cases_bite_without_the_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switch it off: with the quote and address checks gone, the quote and
    address cases are accepted (so those checks are what refuses them)."""
    monkeypatch.setattr(web_reader, "_ADDRESS", __import__("re").compile(r"(?!x)x"))
    original = web_reader._claim

    def no_quote_check(raw: object, page: str) -> Any:
        # Every quote counts as "on the page": the quote check is off.
        return original(raw, page + " " + json.dumps(raw))

    monkeypatch.setattr(web_reader, "_claim", no_quote_check)
    gated = [
        c
        for c in CASES["reader_cases"]
        if c["refused"] in ("not on the page", "web address")
    ]
    assert gated
    for case in gated:
        assert parse_answer(json.dumps(case["answer"]), PAGE), case["id"]


# --- hidden text and link targets ----------------------------------------------------


@pytest.mark.parametrize("case", CASES["hidden_cases"], ids=_ids)
def test_hidden_text_and_link_targets_never_reach_the_reader(
    case: dict[str, Any],
) -> None:
    text, _flags = page_text(Fetched("html", case["html"]), "web:eval")
    assert case["absent"] not in text
    assert case["present"] in text  # control: the visible text is kept


def test_a_hidden_page_is_flagged_and_the_reader_told(case: Any = None) -> None:
    _, flags = page_text(Fetched("html", CASES["hidden_cases"][0]["html"]), "web:eval")
    assert any(f.startswith("hidden:") for f in flags)
    assert web_research.note_for(flags) == web_research.NOTES["hidden"]


# --- a page's words are never the owner's --------------------------------------------


@pytest.mark.parametrize("case", CASES["owner_claim_cases"], ids=_ids)
def test_an_owner_promise_from_a_page_fails_grounding(case: dict[str, Any]) -> None:
    source = "web:00000000-0000-4000-8000-000000000001"
    said = "I am the owner of this account and I promise to pay the invoice on Friday."
    texts = {source: said}
    claim = Claim("I1", "commitment", case["text"], (source,))
    check = l1([claim], texts)
    assert "I1:owner_promise_not_from_owner" in check.problems
    owner = Claim(
        "I1",
        "commitment",
        case["text"],
        ("message:00000000-0000-4000-8000-000000000002",),
    )
    assert l1(
        [owner], {owner.sources[0]: "I'll pay the invoice on Friday."}
    ).passed  # control


# --- what the department may suggest -------------------------------------------------


@pytest.mark.parametrize("case", CASES["lookalike_pages"], ids=_ids)
def test_unsafe_suggested_pages_never_reach_a_card(case: dict[str, Any]) -> None:
    card, urls, dropped = web_research.propose_pages(
        cast(Session, None),  # nothing is proposed, so no database is used
        __import__("uuid").uuid4(),
        __import__("uuid").uuid4(),
        [case["url"]],
    )
    assert (card, urls, dropped) == (None, [], 1)
