"""Router: prompt, structured output, strict parsing (#50)."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

from jarvis_agents.fake import FakeProvider, FakeSpendGuard
from jarvis_agents.gateway import Gateway, Message
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels
from jarvis_agents.router import (
    MAX_HISTORY_MESSAGES,
    MAX_REPLY_CHARS,
    ROUTER_SCHEMA,
    Route,
    RouterOutputError,
    parse_decision,
    route_message,
    system_prompt,
)

OWNER = uuid.UUID("00000000-0000-4000-8000-0000000000aa")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _json(**kw: Any) -> str:
    base: dict[str, Any] = {
        "route": "reply",
        "reply": "Hi!",
        "task_title": "",
        "scope": "",
        "kinds": [],
        "people": [],
    }
    base.update(kw)
    if base["route"] == "personal_ceo" and "kinds" not in kw:
        base["kinds"] = ["reminder"]
    return json.dumps(base)


def test_prompt_uses_the_configured_name_only() -> None:
    prompt = system_prompt("Friday")
    assert prompt.startswith("You are Friday,")
    assert "Jarvis" not in prompt
    assert system_prompt("  \n ").startswith("You are the assistant,")
    assert "\n" not in system_prompt("Bad\nName").split(",")[0]


def test_schema_is_strict() -> None:
    assert ROUTER_SCHEMA["additionalProperties"] is False
    assert set(ROUTER_SCHEMA["required"]) == set(ROUTER_SCHEMA["properties"])


def test_reply_decision_drops_task_fields() -> None:
    d = parse_decision(_json(task_title="x", scope="y"))
    assert d.route is Route.REPLY
    assert (d.task_title, d.scope) == ("", "")


def test_handoff_decision() -> None:
    d = parse_decision(
        _json(
            route="personal_ceo",
            reply="On it.",
            task_title="  Gift   for Maya ",
            scope="Remind me to buy Maya's gift by Friday.",
        )
    )
    assert d.route is Route.PERSONAL_CEO
    assert d.task_title == "Gift for Maya"


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        json.dumps({"route": "reply", "reply": "x"}),
        _json(route="execute"),
        _json(reply=""),
        _json(reply="x" * (MAX_REPLY_CHARS + 1)),
        _json(reply="bell\x07"),
        _json(route="personal_ceo", task_title="", scope="s"),
        _json(route="personal_ceo", task_title="t", scope=""),
        json.dumps(
            {
                "route": "reply",
                "reply": "x",
                "task_title": "",
                "scope": "",
                "kinds": [],
                "people": [],
                "send": "y",
            }
        ),
    ],
)
def test_bad_output_is_refused(text: str) -> None:
    with pytest.raises(RouterOutputError):
        parse_decision(text)


@pytest.mark.anyio
async def test_route_message_call_shape() -> None:
    provider = FakeProvider(script=[_json()])
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    history = [
        Message(role="assistant", content="earlier reply"),  # dropped: not user-first
        *[
            Message(role="user" if i % 2 == 0 else "assistant", content=f"m{i}")
            for i in range(30)
        ],
        Message(role="user", content="latest"),
    ]
    d = await route_message(
        gw, owner_id=OWNER, assistant_name="Friday", history=history
    )
    assert d.route is Route.REPLY
    assert d.request_id is not None
    (call,) = provider.calls
    assert call.model == DEFAULT_MODELS[Role.ROUTER]
    assert call.response_schema == ROUTER_SCHEMA
    assert call.effort.value == "low"
    assert len(call.messages) <= MAX_HISTORY_MESSAGES
    assert call.messages[0].role == "user"
    assert call.messages[-1].content == "latest"
    assert "Friday" in call.system


@pytest.mark.anyio
async def test_history_must_end_with_owner() -> None:
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), FakeProvider(), FakeSpendGuard())
    with pytest.raises(ValueError, match="end with"):
        await route_message(
            gw,
            owner_id=OWNER,
            assistant_name="A",
            history=[
                Message(role="user", content="x"),
                Message(role="assistant", content="y"),
            ],
        )


def test_handoff_carries_its_structured_scope() -> None:
    d = parse_decision(
        _json(
            route="personal_ceo",
            reply="On it.",
            task_title="Gift",
            scope="Remind me to buy Maya's gift.",
            kinds=["reminder", "reminder"],
            people=["  Maya ", ""],
        )
    )
    assert (d.kinds, d.people) == (("reminder",), ("Maya",))
    reply = parse_decision(_json(kinds=["note"], people=["Sam"]))
    assert (reply.kinds, reply.people) == ((), ())  # a reply has no scope


@pytest.mark.parametrize(
    "kw",
    [
        {"kinds": []},  # a hand-off must say what it covers
        {"kinds": ["payment"]},
        {"kinds": ["reminder"], "people": ["x" * 121]},
        {"kinds": ["reminder"], "people": ["p"] * 11},
    ],
)
def test_bad_scopes_are_refused(kw: dict[str, Any]) -> None:
    with pytest.raises(RouterOutputError):
        parse_decision(
            _json(route="personal_ceo", reply="On it.", task_title="T", scope="S", **kw)
        )
