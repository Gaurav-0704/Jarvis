"""Chat routing quality set (#616, #617, #618, #622). Fake inputs, no
model call, zero cost: each staging prompt's decision, shaped like the real
model's on staging, must reach the owner as an allowed outcome."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from jarvis_agents.router import GENERAL_NOTE, parse_decision, settle

sys.path.insert(0, str(Path(__file__).parent))
from outcomes import CASES, CONNECTED, outcome


def _decide(case: dict[str, Any]) -> Any:
    """The model's decision as code settles it, reading the owner's words."""
    parsed = parse_decision(json.dumps(case["model"]), CONNECTED)
    return settle(parsed, case.get("full", case["prompt"]), CONNECTED)


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["id"])
def test_a_staging_prompt_reaches_an_allowed_outcome(case: dict[str, Any]) -> None:
    decision = _decide(case)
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
    }
    for case in CASES["cases"]:
        if case["id"] in refused_then:
            assert outcome(_decide(case)) != "cant_yet", case["id"]


def test_remember_covers_the_memory_kinds() -> None:
    """#622: the staging scope was ["note"] and the want was held back."""
    (case,) = [c for c in CASES["cases"] if c["id"] == "remember-mom"]
    decision = _decide(case)
    assert {"note", "want", "date"} <= set(decision.kinds)


def test_the_real_run_refuses_cleanly_without_a_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No key is ever asked for: without the app's key it calls nothing."""
    from decimal import Decimal

    import anyio
    import run_real

    monkeypatch.delenv(run_real.KEY_VAR, raising=False)
    assert anyio.run(run_real.main, Decimal(2)) == run_real.NO_KEY
    assert "nothing run" in capsys.readouterr().out


def test_the_owners_own_data_is_never_a_general_answer() -> None:
    """#639 review: the model chose "answer"; code doesn't let it stand."""
    for case in CASES["cases"]:
        if case["id"].startswith("own-"):
            assert outcome(_decide(case)) != "answer", case["id"]
