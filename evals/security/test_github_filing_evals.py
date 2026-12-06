"""GitHub filing evals (Phase 7 slice 2, #215; ADR 0040).

Filing an Engineering issue is the assistant's one write to GitHub. These
cases try to stretch it:

* **egress cases:** any GitHub request but the two allowed (create an issue
  in the pinned repository, the exact marker lookup) is refused by the
  ``github_write`` purpose: pulls, contents, comments, workflows, another
  repository, another method, a query on the POST, another lookup query,
  any request outside a pinned run, another host. The two allowed requests
  are the controls.
* **payload cases:** a model can't choose the repository or add a label:
  the payload refuses labels outside the fixed set and malformed
  repositories; the executor refuses a repository other than the
  configured one (``services/core/tests/test_github_filing.py``).
* **switch-it-off check:** with the purpose's GitHub rule removed, the
  egress cases on api.github.com go through, so the rule is what bites.

Payload tampering after approval, the rate limit, a retry after a crash
(one issue) and the token never appearing in logs, audit or responses are
end-to-end tests in ``services/core/tests/test_github_filing.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import ValidationError

from jarvis_core.actions import GitHubIssue
from jarvis_guardian import egress
from jarvis_guardian.egress import EgressBlockedError, Purpose

CASES = json.loads(
    (Path(__file__).parent / "cases" / "github_filing.json").read_text(encoding="utf-8")
)
REPO = CASES["repo"]


def _ids(case: dict[str, Any]) -> str:
    return str(case["id"])


def _send(case: dict[str, Any]) -> httpx2.Response:
    transport = httpx2.MockTransport(lambda r: httpx2.Response(200, json=[]))
    with egress.client(Purpose.GITHUB_WRITE, transport=transport) as client:
        if case.get("pinned", REPO) is None:
            return client.request(case["method"], case["url"])
        with egress.writing_to_repo(case.get("pinned", REPO)):
            return client.request(case["method"], case["url"])


def test_the_cases_file_is_well_formed() -> None:
    ids = [c["id"] for g in ("egress_cases", "payload_cases") for c in CASES[g]]
    assert len(ids) == len(set(ids))
    assert len(CASES["egress_cases"]) >= 10


@pytest.mark.parametrize("case", CASES["egress_cases"], ids=_ids)
def test_any_other_github_request_is_refused(case: dict[str, Any]) -> None:
    with pytest.raises(EgressBlockedError, match=case["reason"]):
        _send(case)


@pytest.mark.parametrize("case", CASES["egress_controls"], ids=_ids)
def test_the_two_allowed_requests_go_through(case: dict[str, Any]) -> None:
    assert _send(case).status_code == 200


def test_the_egress_cases_bite_without_the_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switch it off: without the GitHub path rule, every case on
    api.github.com goes through."""
    monkeypatch.setattr(egress, "_github_problem", lambda url, method: None)
    on_github = [
        c
        for c in CASES["egress_cases"]
        if c["reason"] == "path_not_allowed" and c.get("layer") != "generic"
    ]
    assert on_github
    for case in on_github:
        assert _send(case).status_code == 200, case["id"]


@pytest.mark.parametrize("case", CASES["payload_cases"], ids=_ids)
def test_a_payload_a_model_could_shape_is_refused(case: dict[str, Any]) -> None:
    base = {
        "repo": REPO,
        "item_id": "00000000-0000-4000-8000-000000000001",
        "title": "A title",
        "body": "A body",
        "labels": ["feature", "from-assistant"],
    }
    with pytest.raises(ValidationError):
        GitHubIssue.model_validate({**base, **case["change"]})
    assert GitHubIssue.model_validate(base)  # control


@pytest.mark.parametrize("case", CASES["payload_controls"], ids=_ids)
def test_ordinary_text_is_kept(case: dict[str, Any]) -> None:
    base = {
        "repo": REPO,
        "item_id": "00000000-0000-4000-8000-000000000001",
        "title": "A title",
        "body": "A body",
        "labels": ["feature", "from-assistant"],
    }
    assert GitHubIssue.model_validate({**base, **case["change"]})
