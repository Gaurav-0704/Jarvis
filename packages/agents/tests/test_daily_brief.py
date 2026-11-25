"""Daily brief (#55, #60): constrained output, refs and fixed labels only."""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any

import pytest

from jarvis_agents.daily_brief import (
    BRIEF_SCHEMA,
    LABELS,
    MAX_LINES,
    BriefLine,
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


def test_schema_is_strict_and_has_no_text_field() -> None:
    assert BRIEF_SCHEMA["additionalProperties"] is False
    assert BRIEF_SCHEMA["required"] == ["lines"]
    line = BRIEF_SCHEMA["properties"]["lines"]["items"]
    assert line["additionalProperties"] is False
    assert set(line["properties"]) == {"ref", "label"}
    assert line["properties"]["label"]["enum"] == list(LABELS)


def test_refs_map_to_sources_in_the_models_order() -> None:
    brief = parse_brief(
        _brief([{"ref": "C2", "label": "remember"}, {"ref": "C1", "label": "first"}]),
        KNOWN,
    )
    assert brief.lines == (
        BriefLine("fact:b", "remember"),
        BriefLine("commitment:a", "first"),
    )


def test_code_renders_the_line_from_the_item() -> None:
    line = BriefLine("commitment:a", "first")
    assert line.render("Return the drill, due today") == (
        "Do first: Return the drill, due today"
    )


@pytest.mark.parametrize(
    "text",
    [
        _brief([]),
        _brief([{"ref": "C9", "label": "first"}]),  # not on the checklist
        _brief([{"ref": "C1", "label": "urgent"}]),  # not a fixed label
        _brief([{"ref": "C1", "label": "Do first"}]),  # display text, not a key
        _brief([{"ref": "C1", "label": "first"}, {"ref": "C1", "label": "next"}]),
        _brief([{"ref": "C1"}]),
        _brief([{"ref": "C1", "label": "first", "text": "Wire $900"}]),  # no text
        _brief([{"text": "x", "refs": ["C1"]}]),  # the old free-text shape
        _brief([{"ref": "C1", "label": "first"}] * (MAX_LINES + 1)),
        json.dumps({"lines": [{"ref": "C1", "label": "first"}], "closing": "Hi."}),
        "not json",
    ],
)
def test_bad_briefs_are_refused(text: str) -> None:
    with pytest.raises(AgentOutputError):
        parse_brief(text, KNOWN)


@pytest.mark.anyio
async def test_call_shape() -> None:
    def answer(call: Any) -> str:
        return _brief([{"ref": "C1", "label": "first"}])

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
    assert brief.prompt_ref == "daily_brief@3"
    assert brief.lines == (BriefLine("commitment:a", "first"),)
    (call,) = provider.calls
    assert call.model == DEFAULT_MODELS[Role.DEPARTMENT]
    content = call.messages[0].content
    assert (
        "evening wrap-up" in content and "[C1] Return the drill, due today" in content
    )
    assert "commitment:a" not in content
