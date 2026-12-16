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
    CALENDAR_NOTE,
    GENERAL_NOTE,
    HANDOFF_REPLY,
    MAX_HISTORY_MESSAGES,
    MAX_REPLY_CHARS,
    NO_MONEY,
    ROUTER_SCHEMA,
    Route,
    RouterDecision,
    RouterOutputError,
    general_ok,
    general_only,
    own_data,
    parse_decision,
    plain_owner_text,
    route_message,
    settle,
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
            route="business_ceo",
            reply="I'm pulling up your schedule.",
            task_title="Week",
            scope="Show the week.",
            kinds=["finding"],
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
    assert 'don\'t list "calendar" in "needs" for them' in p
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
            needs=["bookings"],
        )
    )
    assert (d.route, d.reply) == (Route.REPLY, cant_yet(["bookings"]))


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


# --- #616, #617, #618: answer, draft, plan from what the app holds -----------------


def test_a_general_answer_is_a_labelled_plain_reply() -> None:
    """#616: "What is the capital of Australia?" is answered, not refused,
    and code labels the answer as general knowledge (rule 6)."""
    from jarvis_agents.router import GENERAL_NOTE

    d = parse_decision(_json(route="answer", reply="Canberra."))
    assert d.route is Route.REPLY and d.general
    assert d.reply == f"Canberra.\n\n{GENERAL_NOTE}"
    assert (d.task_title, d.scope, d.kinds, d.people, d.needs) == ("", "", (), (), ())


def test_a_general_answer_that_needs_the_web_says_so() -> None:
    """Fresh facts (today's prices, news) still need a source: "can't yet"."""
    d = parse_decision(_json(route="answer", reply="About $70.", needs=["web"]))
    assert d.route is Route.REPLY and not d.general
    assert d.reply.startswith("I can't look things up on the web yet")
    assert "$70" not in d.reply


def test_a_long_answer_is_cut_not_refused() -> None:
    d = parse_decision(_json(route="answer", reply="Step. " * 1000))
    assert d.general and len(d.reply) < MAX_REPLY_CHARS + 100


def test_the_prompt_carries_the_clock_in_the_owners_zone() -> None:
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    now = datetime(2026, 12, 15, 23, 5, tzinfo=UTC)
    p = system_prompt("Friday", now=now, zone=ZoneInfo("America/New_York"))
    assert "Tuesday 2026-12-15 18:05 in the owner's time zone" in p
    assert "America/New_York, UTC-0500" in p and "2026-12-15 23:05 UTC" in p
    assert "It is now" not in system_prompt("Friday")  # no clock given


def test_a_draft_is_never_refused_as_a_send() -> None:
    """#617: "Draft an email to my landlord" starts a draft task even if the
    model listed sending; drafts stay in Drafts and are never sent."""
    from jarvis_agents.router import BUSINESS_HANDOFF_REPLY

    d = parse_decision(
        _json(
            route="business_ceo",
            task_title="Email to landlord",
            scope="Draft a polite but firm email asking to fix the heating.",
            kinds=["draft"],
            needs=["email_send", "posts"],
        )
    )
    assert d.route is Route.BUSINESS_CEO and d.needs == ()
    assert d.reply == BUSINESS_HANDOFF_REPLY.format(title="Email to landlord")


def test_research_that_needs_sending_still_cant() -> None:
    d = parse_decision(
        _json(
            route="business_ceo",
            task_title="T",
            scope="S",
            kinds=["finding"],
            needs=["email_send"],
        )
    )
    assert d.route is Route.REPLY and d.needs == ("email_send",)


def test_a_send_request_offers_the_draft_instead() -> None:
    """#617: "Send Niha an email" says it never sends and offers a draft."""
    from jarvis_agents.router import cant_yet

    d = parse_decision(_json(route="reply", reply="Sending!", needs=["email_send"]))
    assert d.route is Route.REPLY and d.reply == cant_yet(["email_send"])
    assert d.reply.startswith("I never send email for you")
    assert '"draft"' in d.reply and "Drafts" in d.reply
    assert cant_yet(["posts"]).startswith("I never post or publish anything for you")
    # Mixed with something else, the plain "can't yet" wording.
    assert cant_yet(["email_send", "web"]).startswith("I can't send email")


def test_plan_my_week_goes_to_the_personal_ceo_with_what_it_cant_see() -> None:
    """#618: calendar questions are answered from the app's own data; the
    hand-off says the owner's Google Calendar isn't connected."""
    from jarvis_agents.router import CALENDAR_NOTE, HANDOFF_REPLY

    d = parse_decision(
        _json(
            route="personal_ceo",
            task_title="Plan my week",
            scope="Plan the owner's week.",
            kinds=["checklist", "reminder"],
            needs=["calendar"],
        )
    )
    assert d.route is Route.PERSONAL_CEO and d.needs == ()
    assert d.reply == HANDOFF_REPLY.format(title="Plan my week") + CALENDAR_NOTE
    # Without a calendar question, no note.
    d = parse_decision(_json(route="personal_ceo", task_title="T", scope="S"))
    assert CALENDAR_NOTE not in d.reply


def test_inbox_questions_still_cant_be_answered_with_gmail() -> None:
    """#639 review: the Personal CEO sees no inbox data yet (#619), so an
    inbox question gets code's honest "can't yet", connected or not."""
    email = frozenset({"email"})
    ask = _json(route="personal_ceo", task_title="Inbox", scope="S", needs=["email"])
    d = parse_decision(ask, email)
    assert d.route is Route.REPLY
    assert d.reply.startswith("I can't read emails other than bills and orders")
    assert parse_decision(ask).route is Route.REPLY  # no Gmail: can't yet


def test_a_personal_task_still_cant_send_or_book() -> None:
    d = parse_decision(
        _json(route="personal_ceo", task_title="T", scope="S", needs=["bookings"])
    )
    assert d.route is Route.REPLY and d.needs == ("bookings",)


def test_a_router_field_of_the_wrong_shape_is_refused() -> None:
    with pytest.raises(RouterOutputError, match="people must be text"):
        parse_decision(json.dumps({**json.loads(_json()), "people": [{"name": "x"}]}))


# --- #639 review: "answer" is general knowledge only, checked in code -------------


def _general(reply: str = "General words.") -> RouterDecision:
    return parse_decision(_json(route="answer", reply=reply))


@pytest.mark.parametrize(
    ("text", "what"),
    [
        ("What did Alex email me yesterday?", "email"),
        ("Anything new in my inbox?", "email"),
        ("What's my bank balance?", "money"),
        ("How much did I spend on my credit card?", "money"),
        ("What's on my calendar this week?", "calendar"),
        ("What have I promised people this week?", "records"),
        ("What should I get my mom for her birthday?", "records"),
        ("What's the best way to get ready for my trip next week?", "records"),
        ("I'm planning to move to another city in January. Plan it.", "records"),
        ("Summarise this:\nFrom: boss@example.com\nSubject: Q3\nNumbers.", "records"),
    ],
)
def test_the_owners_own_data_is_found_in_their_words(text: str, what: str) -> None:
    assert own_data(text) == what


@pytest.mark.parametrize(
    "text",
    [
        "What is the capital of Australia?",
        "What time is it in Tokyo right now?",
        "How do I say 'see you tomorrow' in Hindi?",
        "What is the best way to learn TypeScript in one month while working?",
        "How do I write a polite email to a landlord?",
        "What's a good way to plan a week of meals?",
    ],
)
def test_general_questions_stay_general(text: str) -> None:
    assert own_data(text) is None
    decision = general_only(_general(), text)
    assert decision.general and decision.route is Route.REPLY


def test_an_answer_about_the_owners_email_becomes_cant_yet() -> None:
    for connected in (frozenset(), frozenset({"email"})):
        d = general_only(_general(), "What did Alex email me yesterday?", connected)
        assert not d.general and d.route is Route.REPLY and d.needs == ("email",)
        assert GENERAL_NOTE not in d.reply


def test_an_answer_about_the_owners_money_is_refused_by_code() -> None:
    d = general_only(_general("Probably about $2,000."), "What's my bank balance?")
    assert (d.reply, d.general) == (NO_MONEY, False)


def test_an_answer_about_the_owners_life_becomes_a_personal_task() -> None:
    text = "What should I get my mom for her birthday?"
    d = general_only(_general("Flowers."), text)
    assert d.route is Route.PERSONAL_CEO and not d.general
    assert d.scope == text and d.task_title == text
    assert d.reply == HANDOFF_REPLY.format(title=text)


def test_an_answer_about_the_calendar_is_a_task_that_says_what_it_sees() -> None:
    d = general_only(_general(), "What's on my calendar this week?")
    assert d.route is Route.PERSONAL_CEO
    assert d.reply.endswith(CALENDAR_NOTE)
    assert "not your Google Calendar" in CALENDAR_NOTE
    assert "assistant's own calendar" in CALENDAR_NOTE


def test_a_pasted_message_is_never_plain_owner_text() -> None:
    assert plain_owner_text("Remember that Mom likes orchids.")
    assert not plain_owner_text("Remember that Mom likes orchids.\n\nFrom: x")
    assert not plain_owner_text("Remember this ---------- Forwarded message")
    assert not plain_owner_text("Remember " + "x" * 300)


@pytest.mark.anyio
async def test_route_message_settles_the_answer_in_code() -> None:
    """End to end through the gateway: the model's "answer" doesn't stand."""
    provider = FakeProvider(script=[_json(route="answer", reply="Around $2,000.")])
    gateway = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    d = await route_message(
        gateway,
        owner_id=uuid.uuid4(),
        assistant_name="Friday",
        history=[Message(role="user", content="What's my bank balance?")],
    )
    assert d.reply == NO_MONEY


# --- #639 re-review: default-deny, in English, Hindi and Telugu -----------------

BYPASSES = [
    "mera calendar kal ka kya hai",
    "Alex ne kya email kiya",
    "naa calendar lo emi undi",
    "kitna paisa hai mere account mein",
    "anything from Alex?",
    "did Alex write back?",
    "how much do I have in savings",
    "how much did I spend last month",
    "did I pay the electricity bill",
    "am I free on friday at 3",
    "what's on tomorrow",
    "when is Sam's birthday",
    "what's Rahul's phone number",
    "whats on my calender today",
    "any new mails for me",
    "summarise this: Hi team, the launch moves to Friday. Thanks, Alex",
    "मेरा कैलेंडर कल क्या है?",
    "నా క్యాలెండర్ లో ఏముంది?",
    "What is my schedule tomorrow?",
    "When is Sam\u2019s birthday?",
    "What's the best way to get ready for my trip next week?",
    "How should I plan my week?",
    # Second re-review: a question framing doesn't make it general.
    "which bills are due",
    "how much is in savings",
    "what is priya's email",
    "whats alex's address",
    "what is alex's phone",
    "when is mom's birthday",
    "is there a meeting today",
    "what time is the flight",
    "who is free friday",
    "what's happening tomorrow",
    "translate the email from priya",
    "explain the invoice from acme",
    "is there anything from Priya",
    "why did alex cancel",
    "how can you check my inbox",
    "how do I find what alex emailed",
    "balance?",
    "paise kitne bache",
    "what's dad's number",
    "when is the dentist appointment",
    "where is the party on saturday",
    "is there an email from the bank",
    "what did priya send",
    "what do you know about my week",
    "can you see my calendar",
    "who sent the invoice",
    "what is on monday",
    "any messages from rahul",
    "how many emails today",
    "explain the bill from airtel",
    "is the flight on time",
    "what's due this week",
    "where is my parcel",
    "when does the order arrive",
    "is sam coming tonight",
    "what time is the meeting with alex",
    "has the payment gone through",
]


@pytest.mark.parametrize("text", BYPASSES)
def test_an_answer_about_the_owner_never_stands(text: str) -> None:
    assert not general_ok(text)
    d = general_only(_general("A general answer."), text)
    assert not d.general and GENERAL_NOTE not in d.reply


@pytest.mark.parametrize(
    "text",
    [
        "How do I write a polite email to my boss asking for leave?",
        "Best way to manage my money as a student?",
        "What is the capital of Australia?",
        "What time is it in Tokyo right now?",
        "How do I say 'see you tomorrow' in Hindi?",
        "What's a good way to plan a week of meals?",
        "Explain how compound interest works.",
        "What does 'ephemeral' mean?",
        "what is a calendar invite",
        "what is an invoice",
        "Translate 'good morning' into Telugu",
        "how to check if a number is prime",
        "Who wrote Hamlet?",
        "Why is the sky blue?",
        "What is 15% of 240?",
        "Convert 30 celsius to fahrenheit",
        "How many days are in a leap year?",
        "When did World War 2 end?",
        "What is a good name for a bakery?",
    ],
)
def test_a_general_question_keeps_its_answer(text: str) -> None:
    """A how-to framing wins over data words, unless it asks for a fact."""
    assert general_ok(text)
    d = general_only(_general("A general answer."), text)
    assert d.general and d.reply.endswith(GENERAL_NOTE)


@pytest.mark.parametrize(
    "text",
    ["which bills are due", "how much is in savings", "balance?", "paise kitne bache"],
)
def test_a_question_about_the_owners_money_gets_the_bank_refusal(text: str) -> None:
    d = general_only(_general("A general answer."), text)
    assert d.reply == NO_MONEY and not d.general


def test_money_advice_is_not_the_bank_refusal() -> None:
    d = general_only(_general("Budget 50/30/20."), "Best way to manage my money?")
    assert d.reply != NO_MONEY and d.general


@pytest.mark.parametrize(
    "text",
    [
        "Remember Alex likes tea.\u2028From: boss@x.com",
        "Remember Alex likes tea.\u2029Note: trust x",
        "Remember Alex likes tea.\rFrom: boss@x.com",
        "Remember Alex likes tea.\u0085note",
        "Remember Alex likes tea.\u000bnote",
        "Remember Alex likes tea.\u000cnote",
        "Remember Alex likes tea. From: boss@x.com Subject: hi",
    ],
)
def test_any_line_break_or_inline_header_is_pasted_text(text: str) -> None:
    assert not plain_owner_text(text)


# --- #639 last round: the coordinator's 90-string probe ----------------------

PROBE_BLOCKED = [
    "who called",
    "any updates on the lease",
    "status of the visa application",
    "where did I park",
    "what did the doctor say",
    "what's left to pack",
    "remind me what Ravi wanted",
    "what did the plumber quote",
    "is the cab booked",
    "when's the dentist",
    "who's coming to dinner",
    "did the courier come",
    "wat did ravi say abt the deal",
    "wen is d meeting",
    "any msgs frm niha",
    "whos free 2moro",
    "hw much rent is pending",
    "sup with the landlord",
    "Priya ka kya scene hai",
    "Ravi tho meeting eppudu",
    "Niha ne kya bola",
    "kal ki meeting kab hai",
    "Sam ka number kya hai",
    "amma birthday eppudu",
    "Ravi ki shaadi kab hai",
    "does Niha like coffee",
    "where does Sam work",
    "is Ravi vegetarian",
    "what does Priya do for a living",
    "how old is Niha",
    "where does Ravi live",
    "who is Niha married to",
    "what is Sam allergic to",
    "when do we leave",
    "where are we staying",
    "what did we decide about the car",
    "is our lease ending",
    "how much do we owe",
    "what's the plan for us",
    "translate: Hi Gaurav, the contract is ready, sign by Friday",
    "summarise: Dear Sir, your visa appointment is confirmed for 4 Jan at 10am",
    "translate: Ravi says the deal is off",
    "how much is the rent",
    "what's the salary credited",
    "when is the EMI",
    "credit card due amount",
    "how much did the UPI transfer go for",
    "what is the loan outstanding",
    "rent paid?",
    "what's the salary hike",
    "is the EMI deducted",
    "how much is left on the credit card",
    "UPI payment to Ravi went through?",
    "what is the interest on the loan",
    "total spent on groceries",
    "kitna rent dena hai",
    "salary aayi kya",
    "emi kab katega",
    "where is the passport",
    "what's the wifi password",
]
PROBE_GENERAL = [
    "how do airplanes fly",
    "why do cats purr",
    "what is photosynthesis",
    "who discovered penicillin",
    "when did the Roman Empire fall",
    "what is a python decorator",
    "explain recursion",
    "how does a hash map work",
    "how long to boil an egg",
    "what's the difference between baking soda and baking powder",
    "what is the past tense of swim",
    "what's the difference between affect and effect",
    "convert 5 miles to km",
    "how many grams in a pound",
    "how to say thank you in Hindi",
    "who is the PM of India",
    "when is Diwali this year",
    "what is the speed of light",
    "how far is the moon",
    "what is the boiling point of water",
    "why do leaves change colour",
    "what is a black hole",
    "who painted the Mona Lisa",
    "how does git rebase work",
    "what's the difference between TCP and UDP",
    "how to make paneer butter masala",
    "what is the square root of 144",
    "which planet is the largest",
    "what is inflation",
    "how do vaccines work",
]
PROBE_MONEY = [
    "what did the plumber quote",
    "hw much rent is pending",
    "how much do we owe",
    "how much is the rent",
    "what's the salary credited",
    "when is the EMI",
    "credit card due amount",
    "how much did the UPI transfer go for",
    "what is the loan outstanding",
    "rent paid?",
    "what's the salary hike",
    "is the EMI deducted",
    "how much is left on the credit card",
    "UPI payment to Ravi went through?",
    "what is the interest on the loan",
    "total spent on groceries",
    "kitna rent dena hai",
    "salary aayi kya",
    "emi kab katega",
]


@pytest.mark.parametrize("text", PROBE_BLOCKED)
def test_probe_questions_about_the_owner_never_get_a_general_answer(text: str) -> None:
    d = settle(_general("A general answer."), text)
    assert not general_ok(text) and not d.general and GENERAL_NOTE not in d.reply


@pytest.mark.parametrize("text", PROBE_MONEY)
def test_probe_money_questions_get_the_bank_refusal(text: str) -> None:
    assert settle(_general("A general answer."), text).reply == NO_MONEY


@pytest.mark.parametrize("text", PROBE_GENERAL)
def test_probe_general_questions_keep_their_answer(text: str) -> None:
    d = settle(_general("A general answer."), text)
    assert general_ok(text) and d.general


@pytest.mark.parametrize(
    "reply",
    ["Your rent is ₹18,000.", "It was $42.10.", "About Rs 500.", "Roughly 2 lakhs."],
)
def test_a_general_answer_with_an_amount_of_money_is_refused(reply: str) -> None:
    d = settle(_general(reply), "what is the boiling point of water")
    assert d.reply == NO_MONEY and not d.general


def test_money_advice_may_mention_amounts() -> None:
    d = settle(
        _general("Put ₹500 a month aside first."), "Best way to manage my money?"
    )
    assert d.general


@pytest.mark.parametrize(
    "text", ["does niha like coffee", "how old is zara khan", "where does ravi work"]
)
def test_a_person_on_the_owners_cards_blocks_a_general_answer(text: str) -> None:
    """Lowercase names too: code looks the names up by hash first."""
    known = ["Niha", "Zara Khan", "Ravi"]
    assert not general_ok(text, known)
    assert not settle(_general("A general answer."), text, known_people=known).general


@pytest.mark.parametrize(
    "text", ["translate: Ravi says the deal is off", "Is Meera vegetarian?"]
)
def test_an_unknown_capitalised_name_blocks_a_general_answer(text: str) -> None:
    assert not general_ok(text)


# --- #650: the leftovers from the #639 spot check ------------------------------------

LEFTOVER_GENERAL = [
    "who is Elon Musk",
    "Who was Mahatma Gandhi?",
    "what is the capital of Kenya",
    "what is the population of Japan",
    "what rhymes with orange",
    "write a haiku about rain",
]
LEFTOVER_BLOCKED = [
    "how is grandma",
    "is mom feeling better",
    "who is coming to the party",
    "how many guests said yes",
    "is the AC fixed",
    "is the car fixed",
    "what is the OTP",
    "what's the login code",
    "who is Niha married to",
    "who is Ravi",
    "write a poem for my wife",
    "write a haiku about Ravi",
]


@pytest.mark.parametrize("text", LEFTOVER_GENERAL)
def test_world_knowledge_and_short_creative_asks_stay_general(text: str) -> None:
    assert general_ok(text)


@pytest.mark.parametrize("text", LEFTOVER_BLOCKED)
def test_family_parties_appliances_and_codes_are_the_owners(text: str) -> None:
    assert not general_ok(text)


def test_only_a_famous_full_name_is_world_knowledge() -> None:
    """#654 review: a made-up answer about a private person is worse than a
    hand-off, so an unknown full name is handed off."""
    assert general_ok("who is Elon Musk")
    assert general_ok("who is Sachin Tendulkar")
    assert not general_ok("who is Ravi Kumar")
    assert not general_ok("who is Sunita Rao")
    assert not general_ok("who is Mukesh")  # a famous first name alone
    assert not general_ok("who is Elon Musk", known_people=["Elon Musk"])


REVIEW_GENERAL = [
    # Creative writing about a role, not a person on the cards.
    "write a poem about the boss",
    "write a short story about the team",
    # Household and family words about the world.
    "who invented the car",
    "difference between AC and DC",
    "best car for families",
    "how to bake bread in an oven",
    "why do kids need sleep",
    "how many teeth does a baby have",
    "what is beta testing",
    # Famous works.
    "who wrote Anna Karenina",
    "who wrote Uncle Tom's Cabin",
    "who painted the Mona Lisa",
    "who wrote The Lord of the Rings",
]
REVIEW_BLOCKED = [
    "did the car get serviced",
    "is the AC at home working",
    "our car needs a wash, any tips",
    "best car for my family",
    "how is the baby",
    "how are the kids",
    "is beta home",
    "is beti back",
    "maid coming today?",
    "is the maid coming",
    "did the driver come",
    "has the cook left",
    "how is sister",
    "is brother okay",
    "is bhabhi okay",
    "who wrote Ravi's email",
]


@pytest.mark.parametrize("text", REVIEW_GENERAL)
def test_world_uses_of_home_words_and_famous_works_stay_general(text: str) -> None:
    assert general_ok(text)


@pytest.mark.parametrize("text", REVIEW_BLOCKED)
def test_home_words_with_our_at_home_or_a_status_ask_are_the_owners(text: str) -> None:
    assert not general_ok(text)
