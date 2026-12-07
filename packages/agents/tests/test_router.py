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


# --- no pretend abilities (#81) ----------------------------------------------------


def test_a_request_needing_a_missing_ability_is_answered_by_code() -> None:
    from jarvis_agents.router import cant_yet

    d = parse_decision(
        _json(
            route="personal_ceo",
            reply="I'm pulling up your schedule.",
            task_title="Week",
            scope="Show the week.",
            needs=["calendar"],
        )
    )
    assert d.route is Route.REPLY
    assert d.reply == cant_yet(["calendar"])
    assert (d.task_title, d.scope, d.kinds, d.people) == ("", "", (), ())
    assert d.needs == ("calendar",)


def test_several_missing_abilities_read_plainly() -> None:
    from jarvis_agents.router import cant_yet

    assert cant_yet(["web", "bookings"]).startswith(
        "I can't look things up on the web or book anything for you yet"
    )
    assert cant_yet(["calendar", "email", "web"]).startswith(
        "I can't read or change your calendar, read your email or look things up"
    )


def test_a_hand_off_reply_is_written_by_code() -> None:
    from jarvis_agents.router import HANDOFF_REPLY

    d = parse_decision(
        _json(
            route="personal_ceo",
            reply="Checking your calendar.",
            task_title="T",
            scope="S",
        )
    )
    assert d.reply == HANDOFF_REPLY.format(title="T")
    assert "calendar" not in d.reply


@pytest.mark.parametrize("needs", [["phone"], ["calendar", 3], "calendar"])
def test_unknown_needs_are_refused(needs: object) -> None:
    with pytest.raises(RouterOutputError):
        parse_decision(_json(needs=needs))


def test_needs_may_be_left_out() -> None:
    d = parse_decision(_json())  # no "needs" field: nothing extra needed
    assert d.needs == () and d.route is Route.REPLY


def test_the_prompt_says_what_isnt_available() -> None:
    p = system_prompt("Friday")
    assert (
        "no access to these: calendar, email, email_send, web, messages, bookings, "
        "posts" in p
    )
    assert "needs calendar" in p
    assert "never say you are" in p
    assert ROUTER_SCHEMA["properties"]["needs"]["items"]["enum"] == [
        "calendar",
        "email",
        "email_send",
        "web",
        "messages",
        "bookings",
        "posts",
    ]


# --- empty model replies where code writes the reply (#92) -------------------------
# After #82 the prompt said a hand-off reply can be empty, but the parser
# refused it, so every hand-off on staging failed ("reply is empty").


def test_a_hand_off_with_an_empty_reply_is_accepted() -> None:
    from jarvis_agents.router import HANDOFF_REPLY

    d = parse_decision(
        _json(route="personal_ceo", reply="", task_title="Priya", scope="S")
    )
    assert d.route is Route.PERSONAL_CEO
    assert d.reply == HANDOFF_REPLY.format(title="Priya")


def test_a_cant_yet_answer_with_an_empty_reply_is_accepted() -> None:
    from jarvis_agents.router import cant_yet

    d = parse_decision(
        _json(
            route="personal_ceo",
            reply="",
            task_title="W",
            scope="S",
            needs=["calendar"],
        )
    )
    assert (d.route, d.reply) == (Route.REPLY, cant_yet(["calendar"]))


def test_an_empty_plain_reply_is_still_refused() -> None:
    with pytest.raises(RouterOutputError, match="reply is empty"):
        parse_decision(_json(route="reply", reply="   "))


def test_the_prompt_and_the_parser_agree_on_empty_hand_off_replies() -> None:
    """The prompt tells the model a hand-off reply can be empty; the parser
    must accept exactly that."""
    assert "the reply" in system_prompt("Friday") and "can be empty" in system_prompt(
        "Friday"
    )
    parse_decision(_json(route="personal_ceo", reply="", task_title="T", scope="S"))
