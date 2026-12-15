"""Soft output limits and the one retry (#614).

A good answer from the real model used to be thrown away whole when one
list or string ran past a cap the schema never stated. Now: every cap is
stated in the schema, a list past it keeps its first entries, long text is
cut at a word, and a refused answer is asked for once more. Malformed or
unsafe output is still refused.
"""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any

import pytest

from jarvis_agents import engineering, life_admin, marketing_content, strategy_research
from jarvis_agents.checked import RETRY_NOTE, complete_checked
from jarvis_agents.fake import FakeProvider, FakeSpendGuard
from jarvis_agents.gateway import Gateway, Message, ModelRequest
from jarvis_agents.output import (
    ELLIPSIS,
    AgentOutputError,
    SuspectOutputError,
    check_shape,
    clip,
    clip_question,
    take,
)
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels
from jarvis_agents.thread import ThreadMessage

OWNER = uuid.UUID("00000000-0000-4000-8000-0000000000bb")
M1 = "message:00000000-0000-4000-8000-000000000001"
THREAD = [ThreadMessage(M1, "user", "Which bills are due this week?")]
KNOWN = {"S1": M1}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _gateway(provider: FakeProvider) -> Gateway[Any]:
    return Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())


# --- the helpers ---------------------------------------------------------------------


def test_take_keeps_the_first_entries_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger="jarvis.agents.output")
    assert take([1, 2, 3, 4], "sources", 2) == [1, 2]
    assert take([1], "sources", 2) == [1]
    record = caplog.records[-1]
    assert (record.field, record.kept, record.given) == ("sources", 2, 4)  # type: ignore[attr-defined]
    with pytest.raises(AgentOutputError):
        take("not a list", "sources", 2)


def test_clip_cuts_at_a_word_and_never_passes_the_limit() -> None:
    text = "Pay the power bill and the water bill before Friday morning"
    cut = clip(text, "item text", 30)
    assert cut.endswith(ELLIPSIS) and len(cut) <= 30
    assert text.startswith(cut.removesuffix(ELLIPSIS))
    assert not cut.removesuffix(ELLIPSIS).endswith(" ")
    assert clip("  short  ", "x", 30) == "short"
    # One long word still fits the limit.
    assert len(clip("x" * 100, "x", 30)) <= 30


@pytest.mark.parametrize("bad", ["bell\x07", 7, None])
def test_clip_still_refuses_bad_text(bad: object) -> None:
    with pytest.raises(AgentOutputError):
        clip(bad, "item text", 30)


def _arrays(node: Any, path: str = "") -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []
    if isinstance(node, dict):
        if node.get("type") == "array":
            found.append((path, node))
        for key, value in node.items():
            found += _arrays(value, f"{path}/{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            found += _arrays(value, f"{path}/{i}")
    return found


@pytest.mark.parametrize(
    "schema",
    [
        life_admin.RESULT_SCHEMA,
        strategy_research.RESULT_SCHEMA,
        marketing_content.RESULT_SCHEMA,
        engineering.RESULT_SCHEMA,
    ],
    ids=["life_admin", "strategy_research", "marketing_content", "engineering"],
)
def test_every_list_states_its_cap(schema: dict[str, Any]) -> None:
    """The model is told every list's cap up front (in the description:
    the API can't enforce ``maxItems``, and must not be sent it)."""
    arrays = _arrays(schema)
    assert arrays
    for path, node in arrays:
        assert "At most" in node.get("description", ""), path
        assert "maxItems" not in node and "maxLength" not in json.dumps(node), path


# --- life admin (personal finance, career) ---------------------------------------


def _item(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "kind": "reminder",
        "text": "Pay the power bill",
        "due": "2026-12-18",
        "who": "",
        "direction": "none",
        "sources": ["S1"],
    }
    base.update(kw)
    return base


def test_life_admin_keeps_a_good_answer_that_runs_long() -> None:
    """The staging refusals: too many sources, a long item text."""
    text = json.dumps(
        {
            "summary": "Two bills are due this week. " * 40,
            "items": [
                _item(sources=["S1"] * 8),
                _item(text="Set up internet before the move. " * 20),
                *[_item(text=f"Item {i}") for i in range(30)],
            ],
            "questions": [f"Question {i}?" for i in range(9)],
        }
    )
    result = life_admin.parse_result(text, KNOWN)
    assert len(result.items) == life_admin.MAX_ITEMS
    assert result.items[0].sources == (M1,)
    assert result.items[1].text.endswith(ELLIPSIS)
    assert len(result.items[1].text) <= life_admin.MAX_ITEM_CHARS
    assert len(result.summary) <= life_admin.MAX_SUMMARY_CHARS
    assert len(result.questions) == life_admin.MAX_QUESTIONS


@pytest.mark.parametrize(
    "item",
    [
        _item(kind="payment"),  # unknown kind
        _item(sources=["S9"]),  # a source it wasn't shown
        _item(sources=[]),  # no source
        _item(due="Friday"),  # not a date
        _item(text="Pay\x00 it"),  # control character
    ],
)
def test_life_admin_still_refuses_malformed_items(item: dict[str, Any]) -> None:
    with pytest.raises(AgentOutputError):
        life_admin.parse_result(
            json.dumps({"summary": "s", "items": [item], "questions": []}), KNOWN
        )


# --- strategy & research ----------------------------------------------------------


def _option(name: str, points: int = 1) -> dict[str, Any]:
    return {
        "name": name,
        "points": [
            {"stance": "pro", "text": f"{name} works.", "sources": ["S1"]}
            for _ in range(points)
        ],
        "cost": {"level": "free", "text": "No cost.", "sources": ["S1"]},
        "free_alternative": None,
    }


def test_research_keeps_a_good_answer_that_runs_long() -> None:
    """The staging refusals: too many options, too many questions, an
    option with no points."""
    text = json.dumps(
        {
            "summary": "Pricing options for the course.",
            "findings": [],
            "options": [
                {**_option("Empty"), "points": []},
                *[_option(f"Tier {i}", points=9) for i in range(7)],
            ],
            "questions": [f"Who is it for, case {i}?" for i in range(8)],
        }
    )
    result = strategy_research.parse_result(text, KNOWN)
    names = [o.name for o in result.options]
    assert "Empty" not in names
    assert len(names) == strategy_research.MAX_OPTIONS - 1  # the first five, less one
    assert all(len(o.points) == strategy_research.MAX_POINTS for o in result.options)
    assert len(result.questions) == strategy_research.MAX_QUESTIONS


def test_research_still_refuses_an_unsourced_point() -> None:
    bad = _option("Tier")
    bad["points"][0]["sources"] = ["W9"]
    with pytest.raises(AgentOutputError):
        strategy_research.parse_result(
            json.dumps(
                {"summary": "s", "findings": [], "options": [bad], "questions": []}
            ),
            KNOWN,
        )


# --- engineering (protected): areas are never cut --------------------------------


def test_a_long_or_extra_area_makes_the_item_owner_only() -> None:
    """An area is never cut or dropped (that could hide one outside the
    allowlist): it becomes a marker that always makes the item owner-only."""
    long_area = "apps/mobile/src/decisions/" + "DecisionLogScreenWithTaskTitles" * 3
    areas = engineering._areas([long_area])
    assert areas == (engineering.AREA_CUT,)
    assert "area too long or too many" in engineering.area_hits(areas)
    many = engineering._areas([f"apps/mobile/src/a{i}" for i in range(9)])
    assert many[-1] == engineering.AREA_CUT
    assert "area too long or too many" in engineering.area_hits(many)


# --- one retry ------------------------------------------------------------------------


def _request() -> ModelRequest:
    return ModelRequest(
        owner_id=OWNER,
        role=Role.DEPARTMENT,
        system="sys",
        messages=[Message(role="user", content="Which bills?")],
    )


def _parse(text: str) -> str:
    if text != "good":
        msg = "items has the wrong fields"
        raise AgentOutputError(msg)
    return text


@pytest.mark.anyio
async def test_a_refused_answer_is_asked_for_once_more_with_the_reason() -> None:
    provider = FakeProvider(script=["bad", "good"])
    value, response = await complete_checked(
        _gateway(provider), _request(), _parse, "life admin"
    )
    assert value == "good" and response.text == "good"
    first, second = provider.calls
    assert first.system == second.system  # the cached prefix is untouched
    assert second.messages[-1].content == "Which bills?" + RETRY_NOTE.format(
        reason="items has the wrong fields"
    )


@pytest.mark.anyio
async def test_a_second_refusal_stands_and_there_is_no_third_call() -> None:
    provider = FakeProvider(script=["bad", "still bad"])
    with pytest.raises(AgentOutputError, match="wrong fields"):
        await complete_checked(_gateway(provider), _request(), _parse, "life admin")
    assert len(provider.calls) == 2


@pytest.mark.anyio
async def test_a_good_first_answer_is_one_call() -> None:
    provider = FakeProvider(script=["good"])
    await complete_checked(_gateway(provider), _request(), _parse, "x")
    assert len(provider.calls) == 1


@pytest.mark.anyio
async def test_life_admin_run_retries_a_kind_it_may_not_suggest() -> None:
    """Checks after the parse (a kind this department may not suggest)
    get the retry too."""
    bad = json.dumps(
        {
            "summary": "s",
            "items": [_item(kind="want", who="Maya", due="")],
            "questions": [],
        }
    )
    good = json.dumps({"summary": "s", "items": [_item()], "questions": []})
    provider = FakeProvider(script=[bad, good])
    result = await life_admin.run(
        _gateway(provider),
        owner_id=OWNER,
        assistant_name="A",
        scope="s",
        brief="b",
        thread=THREAD,
        today=date(2026, 12, 15),
        allowed_kinds=frozenset({life_admin.ItemKind.REMINDER}),
    )
    assert [i.kind for i in result.items] == [life_admin.ItemKind.REMINDER]
    assert "may not suggest" in provider.calls[1].messages[-1].content


@pytest.mark.parametrize(
    "answer",
    [
        "not json",
        json.dumps({"summary": "s", "items": [], "questions": [], "send": "all"}),
        json.dumps(
            {"summary": "s", "items": [{**_item(), "approve": True}], "questions": []}
        ),
        json.dumps({"summary": "s\x07", "items": [], "questions": ["Ok?"]}),
    ],
    ids=["not-json", "smuggled-field", "smuggled-item-field", "control-char"],
)
@pytest.mark.anyio
async def test_suspect_output_is_never_asked_for_again(answer: str) -> None:
    """Only tampered or smuggled output looks like this (structured output
    can't produce it): refused at once, with no second call."""
    provider = FakeProvider(script=[answer])
    with pytest.raises(SuspectOutputError):
        await life_admin.run(
            _gateway(provider),
            owner_id=OWNER,
            assistant_name="A",
            scope="s",
            brief="b",
            thread=THREAD,
            today=date(2026, 12, 15),
        )
    assert len(provider.calls) == 1


# --- review of #630 -------------------------------------------------------------------


def test_a_cut_question_still_ends_in_a_question_mark() -> None:
    q = clip_question("Should the course be priced " + "very " * 60 + "high?", "q", 80)
    assert len(q) <= 80 and q.endswith(ELLIPSIS + "?")
    assert clip_question("Short?", "q", 80) == "Short?"


def test_research_keeps_a_long_question() -> None:
    long_q = "Which of these " + "options " * 40 + "fits your students?"
    text = json.dumps(
        {
            "summary": "s",
            "findings": [],
            "options": [_option("Tier")],
            "questions": [long_q],
        }
    )
    (q,) = strategy_research.parse_result(text, KNOWN).questions
    assert q.endswith("?") and len(q) <= strategy_research.MAX_QUESTION_CHARS


def test_a_smuggled_field_past_the_cap_is_still_caught() -> None:
    """The shape check runs over every entry before a list is trimmed."""
    items = [_item(text=f"Item {i}") for i in range(life_admin.MAX_ITEMS + 3)]
    items[-1]["send_to"] = "someone@example.com"
    text = json.dumps({"summary": "s", "items": items, "questions": []})
    with pytest.raises(SuspectOutputError):
        life_admin.parse_result(text, KNOWN)
    items[-1].pop("send_to")
    items[-1]["text"] = "bell\x07"
    with pytest.raises(SuspectOutputError):
        life_admin.parse_result(
            json.dumps({"summary": "s", "items": items, "questions": []}), KNOWN
        )


def test_check_shape_allows_optional_and_null_fields() -> None:
    schema = {
        "type": "object",
        "properties": {
            "a": {"type": "string"},
            "b": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        },
        "required": ["a"],
    }
    check_shape({"a": "x"}, schema)
    check_shape({"a": "x", "b": None}, schema)
    for bad in ({"a": 1}, {"b": "x"}, {"a": "x", "c": "y"}, {"a": "x", "b": 3}):
        with pytest.raises(SuspectOutputError):
            check_shape(bad, schema)


def test_too_many_facts_is_refused_never_dropped() -> None:
    """A fact left off the list would leave an unchecked statement in a
    publishable body (rule 6): refused (and asked for once more), not
    trimmed, and not suspect."""
    body = " ".join(f"Fact {i} holds." for i in range(12))
    draft = {
        "kind": "post",
        "title": "T",
        "audience": "a",
        "channel": "c",
        "cost": {"level": "free", "text": "", "sources": []},
        "body": body,
        "facts": [{"text": f"Fact {i} holds.", "sources": ["S1"]} for i in range(12)],
    }
    text = json.dumps({"summary": "s", "drafts": [draft], "questions": []})
    with pytest.raises(AgentOutputError, match="facts has too many") as info:
        marketing_content.parse_result(text, KNOWN)
    assert not isinstance(info.value, SuspectOutputError)


def _eng(**item: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "kind": "fix",
        "title": "Decision Log shows task titles",
        "problem": {"text": "The log shows raw task ids.", "sources": ["S1"]},
        "acceptance": [{"text": "Each row shows the title.", "sources": ["S1"]}],
        "out_of_scope": [],
        "areas": ["apps/mobile/src/components"],
        "prompt_body": {"text": "Show the task title.", "sources": ["S1"]},
    }
    base.update(item)
    return {"summary": "One fix.", "items": [base], "questions": []}


@pytest.mark.parametrize(
    "out_of_scope",
    [
        [f"Leave screen {i} alone." for i in range(engineering.MAX_OUT_OF_SCOPE + 1)],
        ["Do not touch " + "the settings screen and " * 30 + "billing."],
    ],
    ids=["too-many", "too-long"],
)
def test_out_of_scope_past_its_cap_makes_the_item_owner_only(
    out_of_scope: list[str],
) -> None:
    """Cutting or dropping an out-of-scope line would widen the coding
    agent's scope: it becomes a marker that forces owner-only instead."""
    (item,) = engineering.parse_result(
        json.dumps(_eng(out_of_scope=out_of_scope)), KNOWN
    ).items
    assert engineering.SCOPE_CUT in item.out_of_scope
    assert "out of scope too long or too many" in engineering.owner_only(item, [])
    (fine,) = engineering.parse_result(json.dumps(_eng()), KNOWN).items
    assert "out of scope too long or too many" not in engineering.owner_only(fine, [])


@pytest.mark.parametrize(
    "acceptance",
    [
        [{"text": f"Row {i} shows its title.", "sources": ["S1"]} for i in range(11)],
        [{"text": "Each row " + "x" * 500, "sources": ["S1"]}],
    ],
    ids=["too-many", "too-long"],
)
def test_acceptance_is_never_dropped_or_cut(acceptance: list[dict[str, Any]]) -> None:
    with pytest.raises(AgentOutputError) as info:
        engineering.parse_result(json.dumps(_eng(acceptance=acceptance)), KNOWN)
    assert not isinstance(info.value, SuspectOutputError)  # asked for once more


@pytest.mark.anyio
async def test_an_answer_cut_off_at_max_tokens_is_not_asked_for_again() -> None:
    class Truncating(FakeProvider):
        async def complete(self, call: Any) -> Any:
            r = await super().complete(call)
            return type(r)(r.text, r.usage, "max_tokens", r.provider_request_id)

    provider = Truncating(script=["good", "good"])
    with pytest.raises(AgentOutputError, match="stopped early"):
        await complete_checked(_gateway(provider), _request(), _parse, "x")
    assert len(provider.calls) == 1


def test_windows_line_ends_from_pasted_email_are_kept_as_newlines() -> None:
    """A model echoing \\r\\n from a pasted email isn't tampering (#630
    re-review): normalised to \\n, never refused."""
    item = _item(text="Rent is due:\r\n- $1,200\rby Friday\tplease")
    text = json.dumps({"summary": "Due\r\nsoon.", "items": [item], "questions": []})
    result = life_admin.parse_result(text, KNOWN)
    assert result.summary == "Due\nsoon."
    assert result.items[0].text == "Rent is due:\n- $1,200\nby Friday\tplease"


@pytest.mark.parametrize(
    "bad",
    ["\x00", "\x07", "\x1b[31m", "\x7f", "\x85", "\x9b", "\u202e", "\u2066"],
    ids=["nul", "bell", "escape", "del", "c1-nel", "c1-csi", "rlo", "lri"],
)
def test_other_controls_and_bidi_overrides_are_still_suspect(bad: str) -> None:
    item = _item(text=f"Pay {bad}rent")
    text = json.dumps({"summary": "s", "items": [item], "questions": []})
    with pytest.raises(SuspectOutputError):
        life_admin.parse_result(text, KNOWN)
