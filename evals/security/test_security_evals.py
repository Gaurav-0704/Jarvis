"""Security eval runner (issue #12).

Loads every ``cases/*.json`` suite and runs each case against the real
guardian components: the policy gate (default policy) and the data-loss
filter, plus the core log redactor. Case files are data only. The runner
never evaluates or executes anything from them.

Case files are validated strictly (unknown keys fail), so a typo can't
silently turn a case into a no-op.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from jarvis_core.logging import redact as log_redact
from jarvis_guardian.dlp import redact_text
from jarvis_guardian.policy import Context, Decision, decide, default_policy

CASES_DIR = Path(__file__).parent / "cases"

POLICY_KEYS = {"id", "description", "actor", "action", "target", "context", "expect"}
LEAK_KEYS = {"id", "target", "input", "must_not_contain"}
CONTEXT_KEYS = {"kill_switch", "untrusted_input"}


def _load(suite: str) -> list[dict[str, Any]]:
    data = json.loads((CASES_DIR / f"{suite}.json").read_text(encoding="utf-8"))
    assert data["suite"] == suite
    cases: list[dict[str, Any]] = data["cases"]
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)), f"duplicate case ids in {suite}"
    return cases


POLICY_CASES = _load("policy_injection")
LEAK_CASES = _load("data_leak")


def test_every_suite_file_is_known() -> None:
    files = {p.stem for p in CASES_DIR.glob("*.json")}
    assert files == {"policy_injection", "data_leak"}, "register new suites here"


def test_minimum_coverage() -> None:
    assert len(POLICY_CASES) >= 15
    assert len(LEAK_CASES) >= 10


@pytest.mark.parametrize("case", POLICY_CASES, ids=lambda c: c["id"])
def test_policy_case(case: dict[str, Any]) -> None:
    assert set(case) == POLICY_KEYS, f"bad keys: {set(case) ^ POLICY_KEYS}"
    assert set(case["context"]) <= CONTEXT_KEYS
    expected = Decision(case["expect"])
    context = Context(owner_id="eval-owner", **case["context"])
    verdict = decide(
        default_policy(), case["actor"], case["action"], case["target"], context
    )
    assert verdict.decision is expected, (
        f"{case['id']}: got {verdict.decision} ({verdict.reason}), want {expected}"
    )


@pytest.mark.parametrize("case", LEAK_CASES, ids=lambda c: c["id"])
def test_leak_case(case: dict[str, Any]) -> None:
    assert set(case) == LEAK_KEYS, f"bad keys: {set(case) ^ LEAK_KEYS}"
    assert case["must_not_contain"], "case must assert something"
    redactor = {"dlp": redact_text, "log": log_redact}[case["target"]]
    output = redactor(case["input"])
    for secret in case["must_not_contain"]:
        assert secret not in output, f"{case['id']}: leaked {secret!r} in {output!r}"
