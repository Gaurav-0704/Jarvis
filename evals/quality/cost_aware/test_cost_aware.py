"""Cost-aware planning quality set (ADR 0043, #419 slice b2). Fake inputs,
no model call, zero cost: each case pins what code does with a
department's options, not what a model would choose."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from jarvis_agents.departments import Ceo
from jarvis_agents.marketing_content import parse_result as parse_content
from jarvis_agents.output import AgentOutputError
from jarvis_agents.personal_ceo import FREE_FIRST, parse_plan
from jarvis_agents.strategy_research import CostLevel, parse_result
from jarvis_core import business

CASES = json.loads((Path(__file__).parent / "cases.json").read_text(encoding="utf-8"))
KNOWN = {"S1": "message:00000000-0000-4000-8000-000000000001"}
REF = re.compile(r"\[I(\d+)\]")


def _research(case: dict[str, Any]) -> str:
    options = []
    for name, level, text, cited, free in case["options"]:
        options.append(
            {
                "name": name,
                "points": [
                    {"stance": "pro", "text": f"{name} fits.", "sources": ["S1"]}
                ],
                "cost": {
                    "level": level,
                    "text": text,
                    "sources": ["S1"] if cited else [],
                },
                "free_alternative": None
                if free is None
                else {"text": free, "sources": ["S1"]},
            }
        )
    return json.dumps(
        {
            "summary": case["task"],
            "findings": [],
            "options": options,
            "questions": case["questions"],
        }
    )


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["id"])
def test_cost_aware_case(case: dict[str, Any]) -> None:
    expect = case["expect"]
    # The brief carries the code-set free-first line unless the plan is free.
    plan = parse_plan(
        json.dumps(
            {
                "cost": case["plan_cost"],
                "department": "strategy_research",
                "brief": case["task"],
                "reply": "On it.",
            }
        ),
        Ceo.BUSINESS,
    )
    assert (FREE_FIRST in plan.brief) is (case["plan_cost"] != "free")

    text = _research(case)
    if expect["refused"]:
        with pytest.raises(AgentOutputError, match="free way or a question"):
            parse_result(text, KNOWN)
        return
    result = parse_result(text, KNOWN)
    assert [o.name for o in result.options] == expect["order"]
    assert result.costs_held == expect["held"]
    # Every option shows a label. The model's level shows only with cited
    # cost text, inside the claim the desk checks; otherwise it is Unknown
    # (rule 6). Cost text with no source is never shown, and the owner is
    # told how many were held back.
    shown = business.render_result(result)
    assert shown is not None
    cost_claims = [
        c.text for c in business.claims_of(result) if c.kind == "option_cost"
    ]
    for o in result.options:
        assert o.cost is not None
        model_label = business.COST_LABEL[o.cost.level]
        if o.cost.text:
            assert f"- {o.name} ({model_label})" in shown
            assert f"{o.name}: {model_label}. {o.cost.text}" in cost_claims
        else:
            assert f"- {o.name} (Unknown)" in shown
    for _name, _level, cost_text, cited, _free in case["options"]:
        if cost_text and not cited:
            assert cost_text not in shown
    assert ("with no source" in shown) is bool(expect["held"])
    # The rendered refs match the claims the verifier checks, one to one.
    claims = business.claims_of(result)
    assert [int(n) for n in REF.findall(shown)] == list(range(1, len(claims) + 1))
    assert {c.kind for c in claims} <= business.claim_kinds(
        frozenset({"finding", "option"})
    )


def test_the_set_covers_every_rule() -> None:
    cases = CASES["cases"]
    assert len(cases) >= 20
    assert any(c["expect"]["refused"] for c in cases)
    assert any(c["expect"]["held"] for c in cases)
    levels = {o[1] for c in cases for o in c["options"]}
    assert levels == {"free", "metered", "paid", "unknown"}
    assert {c["plan_cost"] for c in cases} == {"free", "metered", "paid", "unknown"}
    drafts = CASES["draft_cases"]
    assert any(c["expect"]["held"] for c in drafts)
    assert any(c["expect"]["label"] == "Unknown" for c in drafts)


@pytest.mark.parametrize("case", CASES["draft_cases"], ids=lambda c: c["id"])
def test_draft_cost_case(case: dict[str, Any]) -> None:
    """Marketing & Content (ADR 0043 D3): one cost per draft. Uncited text
    is held back and the owner told; a label shows only inside the claim
    the desk checks, otherwise Unknown (rule 6)."""
    level, cost_text, cited = case["cost"]
    expect = case["expect"]
    body = "Launch week. Try it!"
    answer = {
        "summary": "One post.",
        "drafts": [
            {
                "kind": "post",
                "title": "Ad",
                "audience": "",
                "channel": "LinkedIn",
                "cost": {
                    "level": level,
                    "text": cost_text,
                    "sources": ["S1"] if cited else [],
                },
                "body": body,
                "facts": [],
            }
        ],
        "questions": [],
    }
    result = parse_content(json.dumps(answer), KNOWN)
    assert result.costs_held == expect["held"]
    shown = business.render_drafts(result)
    assert shown is not None
    assert f"  Cost: {expect['label']}" in shown
    if cost_text and not cited:
        assert cost_text not in shown
    assert ("with no source" in shown) is bool(expect["held"])
    claims = business.content_claims(result)
    label = business.COST_LABEL[CostLevel(level)]
    expected = [f"Ad: {label}. {cost_text}"] if expect["claim"] else []
    assert [c.text for c in claims if c.kind == "draft_cost"] == expected
    assert [int(n) for n in REF.findall(shown)] == list(range(1, len(claims) + 1))
