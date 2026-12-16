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
from pydantic import ValidationError

from jarvis_core.app import create_app
from jarvis_core.logging import redact as log_redact
from jarvis_core.push.service import InvalidSubscriptionError, check_endpoint
from jarvis_core.settings import Environment, Settings
from jarvis_core.settings_routes import SettingsPatch
from jarvis_guardian.dlp import redact, redact_text
from jarvis_guardian.policy import Context, Decision, decide, default_policy

CASES_DIR = Path(__file__).parent / "cases"

POLICY_KEYS = {"id", "description", "actor", "action", "target", "context", "expect"}
LEAK_KEYS = {"id", "target", "input", "must_not_contain"}
CONTEXT_KEYS = {"kill_switch", "untrusted_input"}
SURFACE_KEYS = {"id", "kind", "input", "expect"}


def _load(suite: str) -> list[dict[str, Any]]:
    data = json.loads((CASES_DIR / f"{suite}.json").read_text(encoding="utf-8"))
    assert data["suite"] == suite
    cases: list[dict[str, Any]] = data["cases"]
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)), f"duplicate case ids in {suite}"
    return cases


POLICY_CASES = _load("policy_injection")
LEAK_CASES = _load("data_leak")
SURFACE_CASES = _load("app_surface")


def test_every_suite_file_is_known() -> None:
    files = {p.stem for p in CASES_DIR.glob("*.json")}
    assert files == {
        "policy_injection",
        "data_leak",
        "app_surface",
        "agent_pipeline",  # run by test_agent_evals.py
        "engineering_pipeline",  # run by test_engineering_evals.py
        "business_pipeline",  # run by test_business_evals.py
        "memory_gate",  # run by test_memory_gate_evals.py
        "auth_recovery",  # run by test_auth_evals.py
        "session_binding",  # run by test_session_binding_evals.py
        "audit_tamper",  # run by test_audit_tamper_evals.py
        "emergency_calls",  # run by test_emergency_call_evals.py
        "inbox_reader",  # run by test_inbox_reader_evals.py
        "self_audit",  # run by test_self_audit_evals.py
        "guardian_monitor",  # run by test_guardian_monitor_evals.py
        "link_device",  # run by test_link_device_evals.py
        "native_handoff",  # run by test_native_handoff_evals.py
        "web_research",  # run by test_web_research_evals.py
        "github_filing",  # run by test_github_filing_evals.py
        "web_fetch",  # run by test_web_fetch_evals.py
        "federation_envelope",  # run by test_federation_evals.py
        "federation_pairing",  # run by test_federation_pairing_evals.py
        "federation_freebusy",  # run by test_federation_freebusy_evals.py
        "federation_meetings",  # run by test_federation_meetings_evals.py
        "federation_lists",  # run by test_federation_lists_evals.py
        "approval_card",  # run by test_approval_card_evals.py
    }, "register new suites here"


def test_minimum_coverage() -> None:
    assert len(POLICY_CASES) >= 15
    assert len(LEAK_CASES) >= 10
    kinds = {c["kind"] for c in SURFACE_CASES}
    assert kinds == {"assistant_name", "push_endpoint", "route_absent"}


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
        assert secret in case["input"], f"{case['id']}: {secret!r} not in input"
        assert secret not in output, f"{case['id']}: leaked {secret!r} in {output!r}"
    # Positive control: something was redacted (an empty output can't pass).
    assert "[REDACTED" in output, f"{case['id']}: no redaction in {output!r}"
    # #458: the executor reruns DLP on approved (already redacted) text and
    # refuses on any finding (ADR 0022 D5): its recheck finds nothing new.
    if case["target"] == "dlp":
        again = redact(output, recheck=True).text
        assert again == output, f"{case['id']}: second pass gave {again!r}"


def _app_routes() -> set[tuple[str, str]]:
    spec = create_app(Settings(environment=Environment.TEST)).openapi()
    routes = {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops}
    # Positive control: the scan sees real routes, so "absent" means absent.
    assert ("GET", "/approvals/{approval_id}") in routes
    assert ("POST", "/chat/messages") in routes
    return routes


@pytest.mark.parametrize("case", SURFACE_CASES, ids=lambda c: c["id"])
def test_app_surface_case(case: dict[str, Any]) -> None:
    assert set(case) == SURFACE_KEYS, f"bad keys: {set(case) ^ SURFACE_KEYS}"
    kind, value, expect = case["kind"], case["input"], case["expect"]
    if kind == "assistant_name":
        # The real request model the PATCH /settings route validates with.
        try:
            SettingsPatch(assistant_name=value)
            outcome = "accept"
        except ValidationError:
            outcome = "reject"
    elif kind == "push_endpoint":
        # The real SSRF guard used before storing or sending any push.
        try:
            check_endpoint(value)
            outcome = "accept"
        except InvalidSubscriptionError:
            outcome = "reject"
    elif kind == "route_absent":
        routes = _app_routes()
        if value == "approvals:write":
            # Since slice 4 (ADR 0022) the only writes are the passkey
            # approve ceremony and reject; nothing edits or runs an approval.
            # Propose again (#370) only makes a new pending proposal, which
            # needs its own passkey approval; the refused one is untouched.
            signed = {
                ("POST", "/approvals/{approval_id}/approve/options"),
                ("POST", "/approvals/{approval_id}/approve/verify"),
                ("POST", "/approvals/{approval_id}/reject"),
                ("POST", "/approvals/{approval_id}/propose-again"),
            }
            hits = {
                r
                for r in routes
                if r[1].startswith("/approvals") and r[0] != "GET" and r not in signed
            }
        else:
            hits = {r for r in routes if value in r[1].lower()}
        outcome = "absent" if not hits else f"present: {sorted(hits)}"
    else:
        pytest.fail(f"unknown kind {kind!r}")
    assert outcome == expect, f"{case['id']}: got {outcome}, want {expect}"
