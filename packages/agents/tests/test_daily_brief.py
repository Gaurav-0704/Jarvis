"""Daily brief (#55): every line cites the checklist; strict parsing."""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any

import pytest

from jarvis_agents.daily_brief import (
    BRIEF_SCHEMA,
    MAX_LINES,
    Moment,
    parse_brief,
    write_brief,
)
from jarvis_agents.fake import FakeProvider, FakeSpendGuard, StepScript
from jarvis_agents.gateway import Gateway
from jarvis_agents.output import AgentOutputError
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels

KNOWN = {"C1": "commitment:a", "C2": "fact:b"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _brief(lines: list[dict[str, Any]]) -> str:
    return json.dumps({"lines": lines})


def test_schema_is_strict() -> None:
    assert BRIEF_SCHEMA["additionalProperties"] is False
    line = BRIEF_SCHEMA["properties"]["lines"]["items"]
    assert line["additionalProperties"] is False


def test_refs_map_to_sources() -> None:
    brief = parse_brief(
        _brief([{"text": "Drill, then the birthday.", "refs": ["C1", "C2", "C1"]}]),
        KNOWN,
    )
    assert brief.lines[0].sources == ("commitment:a", "fact:b")


@pytest.mark.parametrize(
    "text",
    [
        _brief([]),
        _brief([{"text": "No source.", "refs": []}]),
        _brief([{"text": "Made up.", "refs": ["C9"]}]),
        _brief([{"text": "", "refs": ["C1"]}]),
        _brief([{"text": "x", "refs": ["C1"]}] * (MAX_LINES + 1)),
        _brief([{"text": "x", "refs": ["C1"], "send": "y"}]),
        # no uncited free text (#60): a closing sentence is refused
        json.dumps({"lines": [{"text": "x", "refs": ["C1"]}], "closing": "Hi."}),
        "not json",
    ],
)
def test_bad_briefs_are_refused(text: str) -> None:
    with pytest.raises(AgentOutputError):
        parse_brief(text, KNOWN)


@pytest.mark.anyio
async def test_call_shape() -> None:
    def answer(call: Any) -> str:
        return _brief([{"text": "Return the drill.", "refs": ["C1"]}])

    provider = FakeProvider(responder=StepScript(brief=[answer]))
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    brief = await write_brief(
        gw,
        owner_id=uuid.uuid4(),
        assistant_name="Friday",
        moment=Moment.EVENING,
        today=date(2026, 11, 25),
        items=[("commitment:a", "Return the drill, due today")],
    )
    assert brief.prompt_ref == "daily_brief@2"
    (call,) = provider.calls
    assert call.model == DEFAULT_MODELS[Role.DEPARTMENT]
    content = call.messages[0].content
    assert (
        "evening wrap-up" in content and "[C1] Return the drill, due today" in content
    )
    assert "commitment:a" not in content
