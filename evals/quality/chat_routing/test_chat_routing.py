"""Chat routing quality set (#616, #617, #618, #622). Fake inputs, no
model call, zero cost: each staging prompt's decision, shaped like the real
model's on staging, must reach the owner as an allowed outcome."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from jarvis_agents.router import GENERAL_NOTE, parse_decision

sys.path.insert(0, str(Path(__file__).parent))
from outcomes import CASES, CONNECTED, outcome


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["id"])
def test_a_staging_prompt_reaches_an_allowed_outcome(case: dict[str, Any]) -> None:
    decision = parse_decision(json.dumps(case["model"]), CONNECTED)
    assert outcome(decision) in case["allowed"], case["id"]
    if outcome(decision) == "answer":
        assert decision.reply.endswith(GENERAL_NOTE)  # rule 6: its source


def test_every_issue_has_cases() -> None:
    covered = {i for c in CASES["cases"] for i in c["issues"]}
    assert {616, 617, 618, 622} <= covered


def test_no_staging_refusal_is_left() -> None:
    """On staging these were "can't yet" refusals; none may be now."""
    refused_then = {
        "capital",
        "tokyo-time",
        "translate",
        "learn-ts",
        "email-landlord",
        "linkedin",
        "calendar",
        "plan-week",
        "inbox-today",
    }
    for case in CASES["cases"]:
        if case["id"] in refused_then:
            decision = parse_decision(json.dumps(case["model"]), CONNECTED)
            assert outcome(decision) != "cant_yet", case["id"]


def test_remember_covers_the_memory_kinds() -> None:
    """#622: the staging scope was ["note"] and the want was held back."""
    from jarvis_agents.router import with_memory_kinds

    (case,) = [c for c in CASES["cases"] if c["id"] == "remember-mom"]
    decision = with_memory_kinds(
        parse_decision(json.dumps(case["model"]), CONNECTED), case["prompt"]
    )
    assert {"note", "want", "date"} <= set(decision.kinds)
