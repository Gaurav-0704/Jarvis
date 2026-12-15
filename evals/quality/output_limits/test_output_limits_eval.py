"""Output-limits quality set (#614). Fake inputs, no model call, zero
cost: each staging prompt whose good answer used to be thrown away now
reaches the owner, trimmed to the cap the schema states."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from jarvis_agents import engineering, life_admin, strategy_research

CASES = json.loads((Path(__file__).parent / "cases.json").read_text(encoding="utf-8"))
KNOWN = {"S1": "message:00000000-0000-4000-8000-000000000001"}


def _life_item(text: str, sources: int) -> dict[str, Any]:
    return {
        "kind": "reminder",
        "text": text,
        "due": "2026-12-18",
        "who": "",
        "direction": "none",
        "sources": ["S1"] * sources,
    }


def _option(name: str, points: int = 2) -> dict[str, Any]:
    return {
        "name": name,
        "points": [
            {"stance": "pro", "text": f"{name} reaches students.", "sources": ["S1"]}
        ]
        * points,
        "cost": {"level": "free", "text": "No cost to start.", "sources": ["S1"]},
        "free_alternative": None,
    }


def _research(case: dict[str, Any]) -> dict[str, Any]:
    n = case["given"]
    options = [_option("Newsletter"), _option("YouTube channel")]
    questions = ["Who is the course for?"]
    if case["overflow"] == "options":
        options = [_option(f"Tier {i}") for i in range(n)]
    elif case["overflow"] == "questions":
        questions = [f"What is your goal number {i}?" for i in range(n)]
    elif case["overflow"] == "empty_option":
        options = [{**_option("Penetration pricing"), "points": []}, *options]
    return {
        "summary": case["prompt"],
        "findings": [],
        "options": options,
        "questions": questions,
    }


def _engineering(case: dict[str, Any]) -> dict[str, Any]:
    area = "apps/mobile/src/decisions/" + "x" * case["given"]
    item = {
        "kind": "fix",
        "title": "Decision Log shows task titles",
        "problem": {"text": "The log shows raw task ids.", "sources": ["S1"]},
        "acceptance": [{"text": "Each row shows the task title.", "sources": ["S1"]}],
        "out_of_scope": [],
        "areas": [area],
        "prompt_body": {
            "text": "Show the task title in each Decision Log row.",
            "sources": ["S1"],
        },
    }
    return {"summary": "One fix.", "items": [item], "questions": []}


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["id"])
def test_a_good_answer_that_runs_long_reaches_the_owner(case: dict[str, Any]) -> None:
    dept, overflow, n = case["department"], case["overflow"], case["given"]
    if dept in {"personal_finance", "life_admin"}:
        text = "Pay the deposit. " * (n // 17 + 1) if overflow == "item_text" else "x"
        sources = n if overflow == "sources" else 1
        answer = {
            "summary": "What is due.",
            "items": [_life_item(text, sources)],
            "questions": [],
        }
        (item,) = life_admin.parse_result(json.dumps(answer), KNOWN).items
        assert item.sources == (KNOWN["S1"],)
        assert len(item.text) <= life_admin.MAX_ITEM_CHARS
    elif dept == "strategy_research":
        result = strategy_research.parse_result(json.dumps(_research(case)), KNOWN)
        assert 0 < len(result.options) <= strategy_research.MAX_OPTIONS
        assert all(o.points for o in result.options)
        assert len(result.questions) <= strategy_research.MAX_QUESTIONS
    else:
        # An area is never cut: the item is kept and goes to the owner only.
        result = engineering.parse_result(json.dumps(_engineering(case)), KNOWN)
        (item,) = result.items
        assert "area too long or too many" in engineering.area_hits(item.areas)
