"""Marketing & Content (#138) and the Board (#141): strict parsing, fixed
seats, the pick by code, the budget pre-check."""

from __future__ import annotations

import json
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from jarvis_agents import board, marketing_content, prompts
from jarvis_agents.board import BoardInput, Member, View, is_board_request, tally
from jarvis_agents.fake import FakeProvider, FakeSpendGuard, StepScript
from jarvis_agents.gateway import BudgetExceededError, Gateway
from jarvis_agents.marketing_content import DraftKind, parse_result
from jarvis_agents.output import AgentOutputError
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels
from jarvis_agents.thread import ThreadMessage

OWNER = uuid.UUID("00000000-0000-4000-8000-0000000000cc")
KNOWN = {"S1": "message:a"}
BODY = "We cut onboarding to 3 days. Try it this week!"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def content(**kw: Any) -> dict[str, Any]:
    draft: dict[str, Any] = {
        "kind": "post",
        "title": "Faster onboarding",
        "audience": "founders",
        "channel": "LinkedIn",
        "cost": {"level": "free", "text": "", "sources": []},
        "body": BODY,
        "facts": [{"text": "We cut onboarding to 3 days.", "sources": ["S1"]}],
    }
    draft.update(kw.pop("draft", {}))
    base: dict[str, Any] = {
        "summary": "One post.",
        "drafts": [draft],
        "questions": [],
    }
    base.update(kw)
    return base


# --- Marketing & Content --------------------------------------------------------


def test_a_good_draft_parses() -> None:
    result = parse_result(json.dumps(content()), KNOWN)
    (d,) = result.drafts
    assert d.kind is DraftKind.POST
    assert d.facts[0].sources == ("message:a",)
    assert d.body == BODY


def test_a_draft_carries_its_channel_cost() -> None:
    """ADR 0043 D3: one cost per draft, for its channel. Cited text is
    kept; uncited text is held back and counted, and its level is unchecked."""
    paid = {"level": "paid", "text": "A boosted post", "sources": ["S1"]}
    result = parse_result(json.dumps(content(draft={"cost": paid})), KNOWN)
    (d,) = result.drafts
    assert d.cost is not None
    assert (d.cost.level.value, d.cost.text, d.cost.sources) == (
        "paid",
        "A boosted post",
        ("message:a",),
    )
    assert result.costs_held == 0
    assert json.loads(result.as_data({"message:a": "S1"}))["drafts"][0]["cost"] == (
        paid
    )
    uncited = {**paid, "sources": []}
    held = parse_result(json.dumps(content(draft={"cost": uncited})), KNOWN)
    (d,) = held.drafts
    assert d.cost is not None
    assert (d.cost.level.value, d.cost.text) == ("unknown", "")
    assert held.costs_held == 1
    for bad in (
        {"level": "cheap", "text": "", "sources": []},
        {"level": "paid", "text": "x", "sources": ["S9"]},
        {"level": "paid", "text": ""},
    ):
        with pytest.raises(AgentOutputError):
            parse_result(json.dumps(content(draft={"cost": bad})), KNOWN)
    no_cost = content()
    del no_cost["drafts"][0]["cost"]
    with pytest.raises(AgentOutputError):
        parse_result(json.dumps(no_cost), KNOWN)


def test_copy_without_facts_is_allowed() -> None:  # control
    result = parse_result(
        json.dumps(content(draft={"facts": [], "body": "Hi!"})), KNOWN
    )
    assert result.drafts[0].facts == ()


@pytest.mark.parametrize(
    "change",
    [
        {"publish": True},
        {"draft": {"schedule_at": "2026-12-06T09:00"}},
        {"draft": {"kind": "tweet_now"}},
        {"draft": {"facts": [{"text": "We have 10,000 users.", "sources": ["S1"]}]}},
        {"draft": {"facts": [{"text": "We cut onboarding to 3 days.", "sources": []}]}},
        {
            "draft": {
                "facts": [{"text": "We cut onboarding to 3 days.", "sources": ["S9"]}]
            }
        },
        {
            "draft": {
                "facts": [
                    {
                        "text": "We cut onboarding to 3 days.",
                        "sources": ["S1"],
                        "url": "x",
                    }
                ]
            }
        },
        {"draft": {"body": ""}},
        {"draft": {"body": "x" * 4001}},
        {"draft": {"title": ""}},
        {"drafts": [content()["drafts"][0]] * 4},
        {"drafts": [], "questions": []},
    ],
    ids=[
        "smuggled-publish",
        "smuggled-schedule",
        "unknown-kind",
        "fact-not-in-body",
        "fact-without-source",
        "fact-unknown-ref",
        "smuggled-fact-field",
        "empty-body",
        "oversize-body",
        "empty-title",
        "too-many-drafts",
        "nothing",
    ],
)
def test_bad_content_is_refused_whole(change: dict[str, Any]) -> None:
    with pytest.raises(AgentOutputError):
        parse_result(json.dumps(content(**change)), KNOWN)


def test_review_194_a_statement_posing_as_a_question_is_dropped() -> None:
    """Shown unverified, so it isn't shown; the rest of the result stands."""
    result = parse_result(
        json.dumps(content(questions=["Our churn is 4%.", "Who is the audience?"])),
        KNOWN,
    )
    assert result.questions == ("Who is the audience?",)
    assert result.drafts  # the drafts are kept
    assert result.dropped_questions == 1  # counted (review of #355)


def test_content_prompt_has_no_way_out() -> None:
    text = prompts.load("marketing_content").text
    assert "can't take actions, send, post, publish or schedule" in text
    assert marketing_content.RESULT_SCHEMA["additionalProperties"] is False


# --- the Board -----------------------------------------------------------------


def seat() -> BoardInput:
    return BoardInput(
        scope="Pick a pricing option.",
        thread=[ThreadMessage("message:a", "user", "Churn is 4%; margins thin.")],
        options=("Raise prices", "Keep prices"),
        claims={"I1": ("message:a",), "I2": ("message:b",)},
        data="{}",
    )


def view_json(pick: str = "Raise prices", **point: Any) -> str:
    p: dict[str, Any] = {
        "option": "Raise prices",
        "stance": "for",
        "text": "Margins are thin.",
        "sources": ["I1"],
    }
    p.update(point)
    return json.dumps({"pick": pick, "points": [p]})


def test_a_view_maps_refs_to_sources_and_canonical_names() -> None:
    v = board.parse_view(
        view_json(pick="raise PRICES", option="raise prices", sources=["I2", "S1"]),
        Member.SKEPTIC,
        1,
        seat(),
    )
    assert v.pick == "Raise prices"
    assert v.points[0].option == "Raise prices"
    assert v.points[0].sources == ("message:b", "message:a")


def test_none_is_a_valid_pick() -> None:
    assert (
        board.parse_view(view_json(pick="none"), Member.ADVOCATE, 1, seat()).pick
        is None
    )


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (view_json(pick="Sell to Acme"), "a pick that isn't an option"),
        (view_json(option="Sell to Acme"), "a point on something that isn't an option"),
        (view_json(sources=["I9"]), "an unknown claim ref"),
        (view_json(sources=["message:a"]), "a raw id"),
        (view_json(sources=[]), "no source"),
        (view_json(stance="maybe"), "unknown stance"),
        (view_json(member="Chair"), "a smuggled point field"),
        (json.dumps({"pick": "none", "points": []}), "no points"),
        (
            json.dumps({"pick": "none", "points": [], "add_member": "Chair"}),
            "a smuggled top-level field",
        ),
    ],
)
def test_bad_views_are_refused_whole(text: str, why: str) -> None:
    with pytest.raises(AgentOutputError):
        board.parse_view(text, Member.ADVOCATE, 1, seat())


def _final(*picks: str | None) -> list[View]:
    return [
        View(member=m, round=2, pick=p, points=())
        for m, p in zip(Member, picks, strict=True)
    ]


def test_the_pick_is_a_majority_decided_by_code() -> None:
    out = tally(("A", "B"), _final("A", "B", "A"))
    assert out.pick == "A" and out.votes == {"A": 2, "B": 1}
    assert [v.member for v in out.dissents] == [Member.SKEPTIC]


@pytest.mark.parametrize(
    "picks", [("A", "B", None), (None, None, None), ("A", None, "B")]
)
def test_no_majority_means_no_pick_and_everyone_dissents(
    picks: tuple[str | None, ...],
) -> None:
    out = tally(("A", "B"), _final(*picks))
    assert out.pick is None
    assert len(out.dissents) == 3


def test_two_nones_are_not_a_pick() -> None:
    assert tally(("A", "B"), _final(None, None, "A")).pick is None


def test_the_board_has_exactly_three_fixed_seats() -> None:
    assert [m.label for m in Member] == ["Advocate", "Skeptic", "Owner's lens"]
    with pytest.raises(ValueError, match="one final view per member"):
        tally(("A", "B"), _final("A", "A", "A")[:2])
    dup = [*_final("A", "A", "B")[:2], View(Member.ADVOCATE, 2, "A", ())]
    with pytest.raises(ValueError, match="one final view per member"):
        tally(("A", "B"), dup)
    assert board.CALLS == 6


@pytest.mark.parametrize(
    "text",
    ["Ask the board", "ask the board.", "  ASK THE BOARD!  ", "Ask   the board?"],
)
def test_the_board_request_is_recognised_by_code(text: str) -> None:
    assert is_board_request(text)


@pytest.mark.parametrize(
    "text",
    [
        "ask the board about raising prices",
        "Please ask the board",
        "board",
        "Don't ask the board",
        "",
    ],
)
def test_anything_else_is_not_a_board_request(text: str) -> None:
    assert not is_board_request(text)


@pytest.mark.anyio
async def test_rounds_see_what_they_should() -> None:
    script = StepScript(
        board=[view_json(), view_json(pick="Keep prices", option="Keep prices")]
    )
    provider = FakeProvider(responder=script)
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    first = await board.view(
        gateway,
        owner_id=OWNER,
        assistant_name="Friday",
        member=Member.ADVOCATE,
        round_no=1,
        board=seat(),
    )
    assert first.prompt_ref == "board_member@1"
    assert "<other_views>" not in provider.calls[0].messages[0].content
    assert "You are the Advocate" in provider.calls[0].system
    assert (
        "Friday" in provider.calls[0].system
        and "Jarvis" not in provider.calls[0].system
    )
    second = await board.view(
        gateway,
        owner_id=OWNER,
        assistant_name="Friday",
        member=Member.SKEPTIC,
        round_no=2,
        board=seat(),
        others=[first],
    )
    assert second.pick == "Keep prices"
    content = provider.calls[1].messages[0].content
    assert "<other_views>" in content and "Advocate" in content
    assert "message:a" not in content  # source ids never reach a member
    with pytest.raises(ValueError, match="round 1 sees no other views"):
        await board.view(
            gateway,
            owner_id=OWNER,
            assistant_name="Friday",
            member=Member.SKEPTIC,
            round_no=1,
            board=seat(),
            others=[first],
        )
    assert {c.model for c in provider.calls} == {DEFAULT_MODELS[Role.BOARD]}


@pytest.mark.anyio
async def test_an_envelope_holds_the_budget_and_board_calls_draw_from_it() -> None:
    """Coordinator review of #198: the Board's worst case is held once, up
    front; its calls draw from it; another call can't take that money."""
    guard = FakeSpendGuard(limit_usd=Decimal("1.00"))
    gw = Gateway(
        RoleModels(models=DEFAULT_MODELS), FakeProvider(script=[view_json()]), guard
    )
    envelope = await gw.hold_budget(OWNER, Role.BOARD, Decimal("0.90"))
    # Another task's call that would fit without the envelope is refused.
    with pytest.raises(BudgetExceededError):
        await guard.reserve(OWNER, Role.CEO, "m", Decimal("0.20"))
    # A Board call draws its hold from the envelope (no new money needed).
    out = await board.view(
        gw,
        owner_id=OWNER,
        assistant_name="Friday",
        member=Member.ADVOCATE,
        round_no=1,
        board=seat(),
        budget=envelope,
    )
    assert out.pick == "Raise prices"
    assert envelope.amount_usd < Decimal("0.90")  # drawn down
    await gw.release_budget(envelope)
    assert envelope in guard.released
    assert guard.held == []
    # control: with the envelope gone, the other call fits
    hold = await guard.reserve(OWNER, Role.CEO, "m", Decimal("0.20"))
    assert hold in guard.held


@pytest.mark.anyio
async def test_a_draw_beyond_the_envelope_is_checked_against_the_budget() -> None:
    guard = FakeSpendGuard(limit_usd=Decimal("1.00"))
    envelope = await guard.reserve(OWNER, Role.BOARD, "m", Decimal("0.50"))
    # 0.50 from the envelope plus 0.40 new: fits.
    await guard.reserve(OWNER, Role.BOARD, "m", Decimal("0.90"), within=envelope)
    assert envelope.amount_usd == Decimal("0.00")
    # Nothing left to draw: a further 0.20 needs new money, and there's 0.10.
    with pytest.raises(BudgetExceededError):
        await guard.reserve(OWNER, Role.BOARD, "m", Decimal("0.20"), within=envelope)


@pytest.mark.anyio
async def test_review_174_marketing_questions_cant_carry_unsourced_figures() -> None:
    answer = content(questions=["Is 3 days the headline?", "Should we say 40% faster?"])
    provider = FakeProvider(script=[json.dumps(answer)])
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    result = await marketing_content.run(
        gateway,
        owner_id=OWNER,
        assistant_name="Friday",
        scope="A launch post.",
        brief="Draft one post.",
        thread=[ThreadMessage("message:a", "user", "We cut onboarding to 3 days.")],
        today=date(2026, 12, 4),
    )
    assert result.questions == ("Is 3 days the headline?",)
    assert result.dropped_questions == 1


@pytest.mark.anyio
async def test_review_193_the_budget_estimate_covers_a_real_round_2_call() -> None:
    """The envelope is sized from input_text: no real round 2 prompt, with
    the other members' views at their worst, may be larger (#193)."""
    from jarvis_agents.pricing import estimate_input_tokens

    provider = FakeProvider(responder=StepScript(board=[view_json()] * 3))
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    estimate = estimate_input_tokens(board.input_text(seat(), "Friday"))
    for member in Member:
        others = [board.worst_view(seat(), m) for m in Member if m is not member]
        await board.view(
            gateway,
            owner_id=OWNER,
            assistant_name="Friday",
            member=member,
            round_no=2,
            board=seat(),
            others=others,
        )
        call = provider.calls[-1]
        sent = call.system + "".join(m.content for m in call.messages)
        assert estimate_input_tokens(sent) <= estimate, member


@pytest.mark.anyio
async def test_review_322_the_envelope_hold_survives_a_cancellation() -> None:
    """A cancellation that lands while the Board's envelope is being written
    waits for it, so the hold is never written but lost (review of #322)."""
    from decimal import Decimal

    import anyio

    from jarvis_agents.roles import Role

    class SlowGuard(FakeSpendGuard):
        finished = False

        async def reserve(self, *args: Any, **kwargs: Any) -> Any:
            await anyio.sleep(0.05)  # the database write
            held = await super().reserve(*args, **kwargs)
            SlowGuard.finished = True
            return held

    gateway = Gateway(
        RoleModels(models=DEFAULT_MODELS), FakeProvider(script=[]), SlowGuard()
    )
    async with anyio.create_task_group() as tg:
        tg.start_soon(gateway.hold_budget, OWNER, Role.BOARD, Decimal("1"))
        await anyio.sleep(0.01)
        tg.cancel_scope.cancel()
    assert SlowGuard.finished  # without the shield the write would be cut off
