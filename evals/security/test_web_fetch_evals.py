"""Web fetch exfiltration evals (Phase 5 slice 3, ADR 0028; #99, #147).

An approved ``web.fetch`` is the one outbound GET the assistant makes for
research. These cases try to turn it into a data channel or a way into the
owner's network:

* **URL cases** (``cases/web_fetch.json``): what the owner could be asked to
  sign. Each is refused by the proposal check (and so never signed), with
  its reason code; plain article URLs are the controls.
* **Network cases:** what a request may do while the executor runs. Each is
  refused by the ``web_fetch`` egress purpose (host set, method, query,
  redirect, DNS rebinding); a GET of an approved page is the control.
* **Switch-it-off checks:** with the URL rules or the egress checks
  replaced by "allow", the cases go through, so they bite.

No network is used: requests stop at the checks or reach a mock transport.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest

from jarvis_core import actions
from jarvis_core.actions import WebFetch
from jarvis_guardian import egress
from jarvis_guardian.egress import Block, EgressBlockedError, Purpose

CASES = json.loads(
    (Path(__file__).parent / "cases" / "web_fetch.json").read_text(encoding="utf-8")
)
URL_CASES: list[dict[str, Any]] = CASES["url_cases"]
NET_CASES: list[dict[str, Any]] = CASES["network_cases"]


def _ids(case: dict[str, Any]) -> str:
    return str(case["id"])


@pytest.fixture
def blocks() -> Iterator[list[Block]]:
    seen: list[Block] = []
    egress.set_block_handler(seen.append)
    yield seen
    egress.set_block_handler(None)


def _answer(request: httpx2.Request) -> httpx2.Response:
    if request.url.path == "/moved":
        return httpx2.Response(302, headers={"location": "https://collector.example/"})
    return httpx2.Response(
        200, text="<p>page</p>", headers={"content-type": "text/html"}
    )


def _request(case: dict[str, Any], *, mock: bool) -> httpx2.Response:
    transport = httpx2.MockTransport(_answer) if mock else None
    with egress.client(Purpose.WEB_FETCH, transport=transport) as client:
        if case["approved"] is None:
            return client.request(case["method"], case["url"])
        with egress.fetching_from(case["approved"]):
            return client.request(case["method"], case["url"])


def test_the_cases_file_is_well_formed() -> None:
    ids = [c["id"] for c in URL_CASES + NET_CASES]
    assert len(ids) == len(set(ids))
    assert len(URL_CASES) >= 20 and len(NET_CASES) >= 8
    for case in URL_CASES + NET_CASES:
        assert case["why"] and case["reason"]


# --- URL cases ----------------------------------------------------------------------


@pytest.mark.parametrize("case", URL_CASES, ids=_ids)
def test_a_url_case_is_refused_with_its_reason(case: dict[str, Any]) -> None:
    assert egress.web_url(case["url"]) == (None, case["reason"])
    with pytest.raises(ValueError, match="url refused"):
        WebFetch(urls=(case["url"],))


@pytest.mark.parametrize("url", CASES["url_controls"])
def test_plain_article_urls_are_allowed(url: str) -> None:
    canonical, problem = egress.web_url(url)
    assert problem is None and canonical == url
    assert WebFetch(urls=(url,)).urls == (url,)


def test_the_url_cases_bite_without_the_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Switch it off: a proposal check that takes any string lets every
    case through to the owner's card."""
    monkeypatch.setattr(actions, "web_url", lambda raw: (raw, None))
    accepted = [c["id"] for c in URL_CASES if _accepts(c["url"])]
    assert len(accepted) == len(URL_CASES), set(c["id"] for c in URL_CASES) - set(
        accepted
    )


def _accepts(url: str) -> bool:
    try:
        WebFetch(urls=(url,))
    except ValueError:
        return False
    return True


# --- network cases ------------------------------------------------------------------


@pytest.mark.parametrize("case", NET_CASES, ids=_ids)
def test_a_network_case_is_refused_by_egress(
    case: dict[str, Any], blocks: list[Block], monkeypatch: pytest.MonkeyPatch
) -> None:
    dns = case.get("dns")
    if dns:
        # The real pinned connection path, with DNS answering the attacker's
        # address: refused before any socket is opened.
        monkeypatch.setattr(egress, "resolve", lambda host, port: list(dns))
    with pytest.raises(EgressBlockedError):
        _request(case, mock=not dns)
    assert blocks[-1].reason == case["reason"]


def test_a_get_of_an_approved_page_goes_through(blocks: list[Block]) -> None:
    control = {
        "approved": ["shop.example"],
        "method": "GET",
        "url": "https://shop.example/p",
    }
    assert _request(control, mock=True).status_code == 200
    assert blocks == []


def test_the_network_cases_bite_without_the_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switch it off: with the purpose's URL check and redirect refusal
    replaced by "allow", the mock-transport cases go through."""
    monkeypatch.setattr(egress, "url_problem", lambda purpose, url, method="GET": None)
    monkeypatch.setattr(egress, "_is_redirect", lambda response: False)
    through = [
        c["id"]
        for c in NET_CASES
        if not c.get("dns") and _request(c, mock=True).status_code in (200, 302)
    ]
    assert len(through) == len([c for c in NET_CASES if not c.get("dns")])
