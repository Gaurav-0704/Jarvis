"""Business CEO, Strategy & Research and the router's business route
(#132, #133, #134): strict parsing, CEO boundaries, prompts."""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any

import pytest

from jarvis_agents import business_ceo, personal_ceo, prompts, strategy_research
from jarvis_agents.departments import Ceo, Department, of
from jarvis_agents.fake import FakeProvider, FakeSpendGuard, StepScript
from jarvis_agents.gateway import Gateway, Message
from jarvis_agents.output import AgentOutputError
from jarvis_agents.roles import DEFAULT_MODELS, Role, RoleModels
from jarvis_agents.router import (
    BUSINESS_HANDOFF_REPLY,
    BUSINESS_KINDS,
    PERSONAL_KINDS,
    Route,
    RouterOutputError,
    parse_decision,
    route_message,
    system_prompt,
)
from jarvis_agents.strategy_research import (
    RESULT_SCHEMA,
    Stance,
    parse_result,
)
from jarvis_agents.thread import ThreadMessage

OWNER = uuid.UUID("00000000-0000-4000-8000-0000000000bb")
KNOWN = {"S1": "message:a", "S2": "capture:b"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def research(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "summary": "Two pricing options from your notes.",
        "findings": [{"text": "Churn was 4% last quarter.", "sources": ["S1"]}],
        "options": [
            {
                "name": "Raise prices",
                "cost": {"level": "free", "text": "", "sources": []},
                "free_alternative": None,
                "points": [
                    {"stance": "pro", "text": "Margins are thin.", "sources": ["S1"]},
                    {"stance": "con", "text": "Churn may rise.", "sources": ["S2"]},
                ],
            }
        ],
        "questions": ["What do competitors charge?"],
    }
    base.update(kw)
    return base


# --- Strategy & Research output --------------------------------------------


def test_a_good_result_parses_with_source_ids() -> None:
    result = parse_result(json.dumps(research()), KNOWN)
    assert result.findings[0].sources == ("message:a",)
    (option,) = result.options
    assert option.name == "Raise prices"
    assert [p.stance for p in option.points] == [Stance.PRO, Stance.CON]
    assert option.points[1].sources == ("capture:b",)
    assert result.questions == ("What do competitors charge?",)


def test_questions_alone_are_a_result() -> None:  # positive control
    result = parse_result(json.dumps(research(findings=[], options=[])), KNOWN)
    assert result.findings == () and result.options == ()


def _point(**kw: Any) -> dict[str, Any]:
    base = {"stance": "pro", "text": "x", "sources": ["S1"]}
    base.update(kw)
    return base


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"tool_call": "web.fetch"}, "smuggled top-level field"),
        (
            {"findings": [{"text": "x", "sources": ["S1"], "url": "http://e"}]},
            "smuggled finding field",
        ),
        ({"findings": [{"text": "x", "sources": []}]}, "finding without a source"),
        ({"findings": [{"text": "x", "sources": ["S9"]}]}, "unknown ref"),
        (
            {"findings": [{"text": "x", "sources": ["message:a"]}]},
            "raw id instead of a ref",
        ),
        ({"findings": [{"text": "", "sources": ["S1"]}]}, "empty finding"),
        (
            {
                "options": [
                    {
                        "name": "A",
                        "cost": {"level": "free", "text": "", "sources": []},
                        "free_alternative": None,
                        "points": [_point(sources=[])],
                    }
                ]
            },
            "point without a source",
        ),
        (
            {
                "options": [
                    {
                        "name": "A",
                        "cost": {"level": "free", "text": "", "sources": []},
                        "free_alternative": None,
                        "points": [_point(stance="neutral")],
                    }
                ]
            },
            "unknown stance",
        ),
        (
            {
                "options": [
                    {
                        "name": "A",
                        "cost": {"level": "free", "text": "", "sources": []},
                        "free_alternative": None,
                        "points": [_point(action="post")],
                    }
                ]
            },
            "smuggled point field",
        ),
        (
            {
                "options": [
                    {
                        "name": "A",
                        "cost": {"level": "free", "text": "", "sources": []},
                        "free_alternative": None,
                        "points": [_point()],
                        "pick": True,
                    }
                ]
            },
            "smuggled option field",
        ),
        (
            {
                "options": [
                    {
                        "name": "A",
                        "cost": {"level": "free", "text": "", "sources": []},
                        "free_alternative": None,
                        "points": [_point()],
                    },
                    {
                        "name": "a",
                        "cost": {"level": "free", "text": "", "sources": []},
                        "free_alternative": None,
                        "points": [_point()],
                    },
                ]
            },
            "duplicate option",
        ),
        ({"findings": [], "options": [], "questions": []}, "nothing at all"),
        ({"summary": "bad\x07"}, "control characters"),
    ],
)
def test_bad_research_is_refused_whole(change: dict[str, Any], why: str) -> None:
    with pytest.raises(AgentOutputError):
        parse_result(json.dumps(research(**change)), KNOWN)


def test_schema_is_closed_everywhere() -> None:
    assert RESULT_SCHEMA["additionalProperties"] is False
    finding = RESULT_SCHEMA["properties"]["findings"]["items"]
    option = RESULT_SCHEMA["properties"]["options"]["items"]
    point = option["properties"]["points"]["items"]
    for part in (finding, option, point):
        assert part["additionalProperties"] is False
        assert set(part["required"]) == set(part["properties"])


def test_as_data_shows_refs_not_ids() -> None:
    result = parse_result(json.dumps(research()), KNOWN)
    data = json.loads(result.as_data({"message:a": "S1", "capture:b": "S2"}))
    assert data["findings"][0]["sources"] == ["S1"]
    assert "message:a" not in json.dumps(data)


@pytest.mark.anyio
async def test_the_department_sees_the_thread_and_cites_refs() -> None:
    provider = FakeProvider(script=[json.dumps(research(options=[], questions=[]))])
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    thread = [
        ThreadMessage("message:a", "user", "Churn was 4% last quarter."),
        ThreadMessage("message:z", "assistant", "Noted."),
    ]
    result = await strategy_research.run(
        gateway,
        owner_id=OWNER,
        assistant_name="Friday",
        scope="Summarise my churn notes.",
        brief="List the facts.",
        thread=thread,
        today=date(2026, 12, 4),
    )
    assert result.findings[0].sources == ("message:a",)
    assert result.prompt_ref == "strategy_research@4"
    (call,) = provider.calls
    assert call.response_schema is RESULT_SCHEMA
    assert "[S1] owner: Churn was 4% last quarter." in call.messages[0].content
    assert "message:a" not in call.messages[0].content


@pytest.mark.anyio
async def test_an_assistant_message_is_not_a_source() -> None:
    answer = research(findings=[{"text": "Noted.", "sources": ["S2"]}])
    provider = FakeProvider(script=[json.dumps(answer)] * 2)  # asked once more
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    thread = [
        ThreadMessage("message:a", "user", "Churn was 4%."),
        ThreadMessage("message:z", "assistant", "Noted."),
    ]
    with pytest.raises(AgentOutputError):
        await strategy_research.run(
            gateway,
            owner_id=OWNER,
            assistant_name="Friday",
            scope="s",
            brief="b",
            thread=thread,
            today=date(2026, 12, 4),
        )


@pytest.mark.anyio
async def test_a_dropped_question_cant_excuse_a_paid_option_with_no_free_way() -> None:
    """ADR 0043 D3: the free-first check runs again after questions with
    figures the owner never gave are dropped (review of #419 slice b2)."""
    paid = {
        "name": "Paid host",
        "cost": {"level": "paid", "text": "A monthly plan", "sources": []},
        "free_alternative": None,
        "points": [{"stance": "pro", "text": "Fast.", "sources": ["S1"]}],
    }
    thread = [ThreadMessage("message:a", "user", "Where should the site live?")]
    for questions, refused in (
        (["Would $20 a month be ok?"], True),  # dropped: the owner never said $20
        (["Is a monthly fee ok?"], False),
    ):
        answer = research(findings=[], options=[paid], questions=questions)
        provider = FakeProvider(script=[json.dumps(answer)] * 2)  # asked once more
        gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
        call = strategy_research.run(
            gateway,
            owner_id=OWNER,
            assistant_name="Friday",
            scope="s",
            brief="b",
            thread=thread,
            today=date(2026, 12, 4),
        )
        if refused:
            with pytest.raises(AgentOutputError, match="free way or a question"):
                await call
            continue
        result = await call
        # Cost text with no source is held back, and its level is unchecked.
        (option,) = result.options
        assert option.cost is not None
        assert (option.cost.level.value, option.cost.text) == ("unknown", "")
        assert result.costs_held == 1


# --- CEO boundaries ----------------------------------------------------------


def test_each_ceo_has_only_its_own_departments() -> None:
    assert of(Ceo.PERSONAL) == (
        Department.LIFE_ADMIN,
        Department.PERSONAL_FINANCE,
        Department.CAREER,
    )
    assert of(Ceo.BUSINESS) == (
        Department.STRATEGY_RESEARCH,
        Department.MARKETING_CONTENT,
    )
    personal_enum = personal_ceo.PLAN_SCHEMA["properties"]["department"]["enum"]
    business_enum = business_ceo.PLAN_SCHEMA["properties"]["department"]["enum"]
    assert "strategy_research" not in personal_enum
    assert "life_admin" not in business_enum


def _plan(department: str) -> str:
    return json.dumps(
        {"cost": "free", "department": department, "brief": "b", "reply": "r"}
    )


def test_a_ceo_cannot_activate_another_ceos_department() -> None:
    with pytest.raises(AgentOutputError, match="another CEO"):
        personal_ceo.parse_plan(_plan("strategy_research"))
    with pytest.raises(AgentOutputError, match="another CEO"):
        personal_ceo.parse_plan(_plan("life_admin"), Ceo.BUSINESS)
    # controls
    assert personal_ceo.parse_plan(_plan("life_admin")).department is (
        Department.LIFE_ADMIN
    )
    assert (
        personal_ceo.parse_plan(_plan("strategy_research"), Ceo.BUSINESS).department
        is Department.STRATEGY_RESEARCH
    )


@pytest.mark.anyio
async def test_business_ceo_plans_and_reviews_with_its_own_prompts() -> None:
    script = StepScript(
        business_plan=[_plan("strategy_research")],
        business_review=[
            json.dumps({"verdict": "accept", "notes": "", "reply": "Here it is."})
        ],
    )
    provider = FakeProvider(responder=script)
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    thread = [ThreadMessage("message:a", "user", "Churn was 4%.")]
    plan = await business_ceo.plan_task(
        gateway, owner_id=OWNER, assistant_name="Friday", scope="s", thread=thread
    )
    assert plan.department is Department.STRATEGY_RESEARCH
    assert plan.prompt_ref == "business_ceo_plan@4"
    result = parse_result(
        json.dumps(research()), {"S1": "message:a", "S2": "message:a"}
    )
    review = await business_ceo.review_result(
        gateway,
        owner_id=OWNER,
        assistant_name="Friday",
        scope="s",
        brief=plan.brief,
        thread=thread,
        result=result,
    )
    assert review.prompt_ref == "business_ceo_review@2"
    assert script.seen == ["business_plan", "business_review"]
    assert {c.model for c in provider.calls} == {DEFAULT_MODELS[Role.CEO]}
    assert "Friday" in provider.calls[0].system
    assert "Jarvis" not in provider.calls[0].system
    assert "<read_pages>" not in provider.calls[0].messages[0].content


@pytest.mark.anyio
async def test_the_plan_is_told_the_tasks_read_pages() -> None:
    """#620: "none is in this task yet" while a page had been read."""
    script = StepScript(business_plan=[_plan("strategy_research")])
    provider = FakeProvider(responder=script)
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    thread = [ThreadMessage("message:a", "user", "Would penetration pricing work?")]
    await business_ceo.plan_task(
        gateway,
        owner_id=OWNER,
        assistant_name="Friday",
        scope="s",
        thread=thread,
        pages=[("W1", "vendor.example"), ("W2", "blog.example")],
    )
    content = provider.calls[0].messages[0].content
    assert "<read_pages>" in content
    assert "[W1] vendor.example, read in this task" in content
    assert "[W2] blog.example, read in this task" in content
    assert "Never say no page is in the task" in provider.calls[0].system


def test_business_prompts_are_pinned_and_forbid_outbound() -> None:
    for name in ("business_ceo_plan", "business_ceo_review", "strategy_research"):
        prompt = prompts.load(name)
        assert prompt.version >= 1
        assert prompt.placeholders == {"assistant_name"}
        assert "post" in prompt.text and "tools" in prompt.text
    assert "no web access" in prompts.load("strategy_research").text


# --- Router -----------------------------------------------------------------


def _route(**kw: Any) -> str:
    base: dict[str, Any] = {
        "route": "business_ceo",
        "reply": "",
        "task_title": "Pricing",
        "scope": "Compare the two pricing options in my notes.",
        "kinds": ["finding", "option"],
        "people": [],
        "needs": [],
    }
    base.update(kw)
    return json.dumps(base)


def test_business_handoff() -> None:
    decision = parse_decision(_route())
    assert decision.route is Route.BUSINESS_CEO
    assert decision.route.ceo is Ceo.BUSINESS
    assert Route.PERSONAL_CEO.ceo is Ceo.PERSONAL
    assert Route.REPLY.ceo is None
    assert decision.kinds == ("finding", "option")
    assert decision.reply == BUSINESS_HANDOFF_REPLY.format(title="Pricing")


@pytest.mark.parametrize(
    "kw",
    [
        {"kinds": ["reminder"]},  # a personal kind on a business task
        {"kinds": []},
        {"kinds": ["finding", "post"]},
        {"people": ["Maya"]},
        {"task_title": ""},
        {"scope": ""},
    ],
)
def test_bad_business_scopes_are_refused(kw: dict[str, Any]) -> None:
    with pytest.raises(RouterOutputError):
        parse_decision(_route(**kw))


def test_a_personal_task_cant_take_business_kinds() -> None:
    with pytest.raises(RouterOutputError):
        parse_decision(_route(route="personal_ceo", kinds=["finding"]))
    # control
    ok = parse_decision(_route(route="personal_ceo", kinds=["reminder"]))
    assert ok.route is Route.PERSONAL_CEO


def test_kind_sets_dont_overlap() -> None:
    assert not set(PERSONAL_KINDS) & set(BUSINESS_KINDS)


def test_a_business_request_needing_the_web_goes_to_the_business_ceo() -> None:
    """Slice 3b (ADR 0029): research reads pages the owner approves."""
    assert parse_decision(_route(needs=["web"])).route is Route.BUSINESS_CEO


def test_review_296_web_is_for_research_hand_offs_only() -> None:
    """Drafts (Marketing & Content) can't use web pages: "can't yet"."""
    for kinds in (["draft"], ["finding", "draft"]):
        decision = parse_decision(_route(needs=["web"], kinds=kinds))
        assert decision.route is Route.REPLY
    assert (
        parse_decision(_route(needs=["web"], kinds=["option"])).route
        is Route.BUSINESS_CEO
    )  # control


def test_a_business_request_needing_anything_else_starts_nothing() -> None:
    for need in (["bookings"], ["web", "email"]):
        decision = parse_decision(_route(needs=need))
        assert decision.route is Route.REPLY
        assert decision.task_title == "" and decision.kinds == ()


def test_the_prompt_describes_both_ceos() -> None:
    prompt = system_prompt("Friday")
    assert '"business_ceo"' in prompt and '"personal_ceo"' in prompt
    assert "finding" in prompt and "option" in prompt


@pytest.mark.anyio
async def test_router_hands_business_work_off() -> None:
    provider = FakeProvider(script=[_route()])
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    decision = await route_message(
        gateway,
        owner_id=OWNER,
        assistant_name="Friday",
        history=[Message(role="user", content="Compare my two pricing options.")],
    )
    assert decision.route is Route.BUSINESS_CEO


def test_a_follow_up_in_a_task_drops_scope_fields_instead_of_refusing() -> None:
    """In a task thread the task's scope is fixed; the router's scope fields
    are ignored, so they can't make a follow-up fail (review finding 2)."""
    for text in (
        _route(people=["Sam"]),
        _route(route="personal_ceo", kinds=["finding"]),
        _route(task_title="", scope="", kinds=[]),
    ):
        with pytest.raises(RouterOutputError):  # control: a new task refuses
            parse_decision(text)
        decision = parse_decision(text, in_task=True)
        assert (
            decision.task_title,
            decision.scope,
            decision.kinds,
            decision.people,
        ) == (
            "",
            "",
            (),
            (),
        )
    # A need still answers "can't yet" in a task thread.
    assert parse_decision(_route(needs=["bookings"]), in_task=True).route is Route.REPLY


def test_review_167_kinds_must_belong_to_the_route() -> None:
    """One router schema holds every CEO's kinds, so code ties them to the
    route: a personal hand-off with a business kind (or the reverse) is
    refused, next to the plain hand-offs as controls."""
    personal = {"route": "personal_ceo", "scope": "Remind me about rent."}
    assert (
        parse_decision(_route(**personal, kinds=["reminder"])).route
        is Route.PERSONAL_CEO
    )
    with pytest.raises(RouterOutputError, match="unknown kind"):
        parse_decision(_route(**personal, kinds=["reminder", "finding"]))
    assert parse_decision(_route(kinds=["finding"])).route is Route.BUSINESS_CEO
    with pytest.raises(RouterOutputError, match="unknown kind"):
        parse_decision(_route(kinds=["finding", "reminder"]))


@pytest.mark.anyio
async def test_review_174_questions_cant_carry_unsourced_figures() -> None:
    """Through run(): a question with a figure the owner never gave is
    dropped and counted; the owner's own figures (punctuation aside) stay."""
    questions = [
        "What do competitors charge?",  # no figure: kept
        "Is 30 dollars still right after churn of 4%?",  # owner's figures
        "Did you know rivals charge 12 dollars?",  # unsourced figure
        "Should we expand in 2027?",  # a year as a time phrase: kept
    ]
    provider = FakeProvider(
        script=[json.dumps(research(options=[], questions=questions))]
    )
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    thread = [
        ThreadMessage(
            "message:a", "user", "Churn was 4%. We charge 30 dollars, as of 2026."
        ),
    ]
    result = await strategy_research.run(
        gateway,
        owner_id=OWNER,
        assistant_name="Friday",
        scope="Pricing.",
        brief="Lay it out.",
        thread=thread,
        today=date(2026, 12, 4),
    )
    assert result.questions == (
        "What do competitors charge?",
        "Is 30 dollars still right after churn of 4%?",
        "Should we expand in 2027?",
    )
    assert result.dropped_questions == 1


@pytest.mark.parametrize(
    ("question", "kept"),
    [
        ("Is Q4 the right launch window?", True),  # a quarter label
        ("Should we expand in 2027?", True),  # a year as a time phrase
        ("Did revenue reach $2027 last month?", False),  # money, not a year
        ("Is 2027% growth realistic?", False),  # a percentage
        ("Can we hit 12 dollars in Q3?", False),  # unsourced money
        ("Can we hit 30 dollars in Q3?", True),  # the owner's money, a quarter
    ],
)
def test_review_329_years_and_quarters_pass_money_and_percentages_dont(
    question: str, kept: bool
) -> None:
    from jarvis_agents.strategy_research import sourced_questions

    owner = "We charge 30 dollars."
    assert (sourced_questions([question], owner) == (question,)) is kept


@pytest.mark.parametrize(
    "question",
    [
        "Should we price it at 2026€?",
        "Is 2026bn the market size?",
        "Is ₹2026 a fair price?",
        "Was it ¥1999 last year?",
        "Can we charge 2026 CHF?",
        "Is 2000 pct growth possible?",
        "Is 2026 per cent too high?",
        "Should we cut 2026 bps?",
        "Should we target the 2000 customers?",
        # Re-verify of #355: amounts after for/of/by, and a lower-case code.
        "Should we sell for 2000 a seat?",
        "Is a base of 2000 users enough?",
        "Can we grow by 2000 customers?",
        "Is a price of 2000 fair?",
        "Should we hire for 1999 per month?",
        "Can we grow by 2000 usd?",
        "Is it for 2000 and 2001 users?",  # "and" doesn't make counts a time
    ],
)
def test_review_355_money_rates_and_counts_never_pass_as_years(question: str) -> None:
    """The reviewer's probes: every one is an amount, a rate or a count."""
    from jarvis_agents.strategy_research import sourced_questions

    assert sourced_questions([question], "We charge 30 dollars.") == ()


@pytest.mark.parametrize(
    "question",
    [
        "Should we launch in 2026, and grow?",
        "Should we expand in 2027?",
        "Should we launch in 2026 or 2027?",
        "Can we ship by Q4 2026?",
        "Has it changed since 1999?",
        "Is Q3 too early?",
    ],
)
def test_review_355_years_and_quarters_as_times_pass(question: str) -> None:
    from jarvis_agents.strategy_research import sourced_questions

    assert sourced_questions([question], "We charge 30 dollars.") == (question,)
