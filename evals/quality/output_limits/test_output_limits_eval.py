"""Output-limits quality set (#614). Fake inputs, no model call, zero
cost: each staging prompt whose good answer used to be thrown away now
reaches the owner, trimmed to the cap the schema states."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import anyio
import pytest

from jarvis_agents import engineering, life_admin, marketing_content, strategy_research
from jarvis_agents.fake import FakeProvider, FakeSpendGuard
from jarvis_agents.gateway import Gateway
from jarvis_agents.output import AgentOutputError
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_agents.thread import ThreadMessage

CASES = json.loads((Path(__file__).parent / "cases.json").read_text(encoding="utf-8"))
# Distinct refs, one per owner message, as a real inbox task has.
KNOWN = {
    f"S{i}": f"message:00000000-0000-4000-8000-00000000000{i}" for i in range(1, 10)
}


def _life_item(text: str, sources: int) -> dict[str, Any]:
    return {
        "kind": "reminder",
        "text": text,
        "due": "2026-12-18",
        "who": "",
        "direction": "none",
        "sources": [f"S{i + 1}" for i in range(sources)],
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
        # The first sources are kept, in order, each a distinct message.
        assert item.sources == tuple(KNOWN[f"S{i + 1}"] for i in range(min(sources, 5)))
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


# --- one retry (#630 review) ----------------------------------------------------------

OWNER = uuid.UUID("00000000-0000-4000-8000-0000000000bb")


def _thread(prompt: str) -> list[ThreadMessage]:
    return [ThreadMessage(KNOWN["S1"], "user", prompt)]


def _life(first: str, fixed: bool) -> str:
    item = _life_item("Pay the power bill", 1)
    if not fixed:
        item["sources"] = ["S9"]  # a message the department wasn't shown
    return json.dumps({"summary": "Due this week.", "items": [item], "questions": []})


def _research_answer(first: str, fixed: bool) -> str:
    option = _option("Tiered pricing")
    if not fixed:
        option["points"][0]["sources"] = ["S9"]
    return json.dumps(
        {"summary": "Options.", "findings": [], "options": [option], "questions": []}
    )


def _content(first: str, fixed: bool) -> str:
    n = 2 if fixed else 12
    body = " ".join(f"Point {chr(65 + i)} is true." for i in range(n))
    draft = {
        "kind": "post",
        "title": "Open to roles",
        "audience": "recruiters",
        "channel": "LinkedIn",
        "cost": {"level": "free", "text": "", "sources": []},
        "body": body,
        "facts": [
            {"text": f"Point {chr(65 + i)} is true.", "sources": ["S1"]}
            for i in range(n)
        ],
    }
    return json.dumps({"summary": "One post.", "drafts": [draft], "questions": []})


def _eng_answer(first: str, fixed: bool) -> str:
    answer = _engineering({"given": 0})
    item = answer["items"][0]
    item["areas"] = ["apps/mobile/src/components"]
    n = 1 if fixed else engineering.MAX_CRITERIA + 1
    item["acceptance"] = [
        {"text": f"Row {i} shows its title.", "sources": ["S1"]} for i in range(n)
    ]
    return json.dumps(answer)


ANSWERS: dict[str, Callable[[str, bool], str]] = {
    "personal_finance": _life,
    "strategy_research": _research_answer,
    "marketing_content": _content,
    "engineering": _eng_answer,
}


def _run(case: dict[str, Any], gateway: Gateway[Any]) -> Any:
    common: dict[str, Any] = {
        "owner_id": OWNER,
        "assistant_name": "Ada",
        "scope": case["prompt"],
        "thread": _thread(case["prompt"]),
        "today": date(2026, 12, 15),
    }
    run: Any = {
        "personal_finance": life_admin.run,
        "strategy_research": strategy_research.run,
        "marketing_content": marketing_content.run,
        "engineering": engineering.run,
    }[case["department"]]
    if case["department"] != "engineering":
        common["brief"] = case["prompt"]
    return anyio.run(lambda: run(gateway, **common))


@pytest.mark.parametrize("case", CASES["retry"], ids=lambda c: c["id"])
def test_a_refused_answer_is_asked_for_once_more(case: dict[str, Any]) -> None:
    make = ANSWERS[case["department"]]
    fixed = case["second"] == "fixed"
    provider = FakeProvider(
        script=[make(case["first"], False), make(case["first"], fixed)]
    )
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    if fixed:
        result = _run(case, gateway)
        assert result.summary
    else:
        with pytest.raises(AgentOutputError):
            _run(case, gateway)
    assert len(provider.calls) == 2  # once more, never a third time
    assert "refused by a code check" in provider.calls[1].messages[-1].content
