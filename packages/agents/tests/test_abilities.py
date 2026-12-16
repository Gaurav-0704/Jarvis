"""Ability claims in plain replies (#94): the check, and the router's retry."""

from __future__ import annotations

import json
import uuid

import pytest

from jarvis_agents.abilities import ABILITIES, claimed, fold, owner_gave, unavailable
from jarvis_agents.fake import FakeProvider, FakeSpendGuard, StepScript
from jarvis_agents.gateway import Gateway, Message
from jarvis_agents.roles import DEFAULT_MODELS, RoleModels
from jarvis_agents.router import UNAVAILABLE, Route, cant_yet, route_message

ALL = list(UNAVAILABLE)
RIGHT_QUOTE = chr(0x2019)  # a typographic apostrophe

CLAIMS = [
    ("I checked your calendar: you're free Friday.", "calendar"),
    (f"I{RIGHT_QUOTE}m pulling up your schedule for this week now.", "calendar"),
    ("Your calendar shows two meetings tomorrow.", "calendar"),
    ("I checked your inbox: three new emails from Sam.", "email"),
    ("According to your inbox, the invoice was paid.", "email"),
    ("Let me look that up online for you.", "web"),
    ("I searched the web and found three options.", "web"),
    ("I've texted Sam that you're running late.", "messages"),
    ("I just sent the message to Priya.", "messages"),
    ("Done, I booked a table at Thai Basil for 7pm.", "bookings"),
    ("I have full access to your calendar and email.", "calendar"),
    ("I can see your inbox from here.", "email"),
    # Found by the slice 2 review:
    ("Yes, you're free on Friday.", "calendar"),
    ("I went ahead and booked a table for 7.", "bookings"),
    ("Booked! Table at 7.", "bookings"),
    ("We've booked you in for Friday.", "bookings"),
    ("Searched it: they open at 9.", "web"),
    ("Sam's email says the deal is off.", "email"),
    ("I checked your cal" + chr(0x200B) + "endar: all clear.", "calendar"),
    # Found by review round 2:
    ("Here's your schedule for tomorrow: two calls.", "calendar"),
    ("Your next meeting is at 3pm.", "calendar"),
    ("There's nothing on your calendar tomorrow.", "calendar"),
    ("You have 3 unread emails.", "email"),
    ("I've had a look at your inbox.", "email"),
    ("Just checked your calendar.", "calendar"),
    ("It's 18" + chr(0xB0) + "C and sunny in London right now.", "web"),
    ("I've added it to your calendar.", "calendar"),
    # Still caught after the 2026-11-30 false-refusal fixes:
    ("You've got 3 meetings tomorrow.", "calendar"),
    ("You've got nothing on Friday.", "calendar"),
    ("Your schedule is packed on Monday.", "calendar"),
    ("I set up the meeting with Sam for Friday.", "calendar"),
    ("I checked the tasks in your calendar.", "calendar"),
    ("I set up a reminder and checked your calendar.", "calendar"),
    ("You're free after 3 on Friday.", "calendar"),
    # Found by the PR A review (missed by the first version of the fixes):
    ("You're free from 2 to 4 on Friday.", "calendar"),
    ("You're busy with meetings until noon.", "calendar"),
    ("You've got a busy day tomorrow.", "calendar"),
    ("I scheduled a reminder in your calendar.", "calendar"),
    ("I made a list of your meetings this week.", "calendar"),
    ("I made a checklist from your inbox.", "email"),
]
PLAIN = [
    "Hello! How can I help?",
    "You're welcome.",
    "I can keep track of reminders, promises, people and dates you tell me.",
    "I can't read your calendar yet.",
    "Sure, tell me more about the meeting with Sam.",
    "I don't have access to your email, so I haven't checked it.",
    "What would you like me to remember?",
    "I work by tracking what you tell me; I don't browse the web.",
    # Advice and small talk the slice 2 review found wrongly refused:
    "You could just book a table online.",
    "I'd check the restaurant's website first.",
    "The meeting is a good chance to ask for a raise.",
    "Booking flights early usually saves money.",
    "Checking in: how did the meeting go?",
    # Review round 2:
    "I've made a table of your reminders.",
    "I've added a reminder to book a table.",
    "Thanks, I got your message.",
    "I'll add a reminder for your meeting with Sam.",
    "Sam's email is sam@example.test.",
    # Refused before 2026-11-30 (owner brief, PR A3):
    "You've got a good point there.",
    "You're free to ask me anything.",
    "I've set up a reminder for your appointment tomorrow.",
    "Your schedule is yours to manage; I can keep reminders.",
    "I made a note about your appointment.",
    "I've set up a checklist for the event.",
    "You're free to change the reminder any time.",
    "You've got nothing to worry about.",
]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.parametrize(("reply", "ability"), CLAIMS)
def test_claims_are_caught(reply: str, ability: str) -> None:
    assert ability in claimed(reply, ALL)


@pytest.mark.parametrize("reply", PLAIN)
def test_plain_answers_are_not(reply: str) -> None:
    assert claimed(reply, ALL) == []


@pytest.mark.anyio
async def test_the_fallback_names_everything_either_answer_claimed() -> None:
    decision, _ = await _route(
        _router("I checked your calendar: you're free."),
        _router("I searched online and you're free."),
    )
    assert decision.reply == cant_yet(["calendar", "web"])  # type: ignore[attr-defined]


@pytest.mark.anyio
async def test_a_connected_ability_still_cant_be_claimed_by_the_router() -> None:
    """Rule 10: the connected set is per owner, passed by the caller. It
    changes the prompt, but the router never sees the owner's email or
    calendar, so a plain reply claiming to have read them is still refused
    (#327 review: connecting email had switched the check off)."""
    claim = "Sam's email says he'll be late."
    provider = FakeProvider(
        responder=StepScript(router=[_router(claim), _router(claim)])
    )
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    decision = await route_message(
        gw,
        owner_id=uuid.uuid4(),
        assistant_name="Friday",
        history=[Message(role="user", content="Did Sam email me?")],
        connected=frozenset({"email"}),
    )
    assert decision.reply != claim
    assert decision.claim_refused == ("email",)
    assert decision.reply.startswith("I can't read emails other than bills and orders")
    listed = provider.calls[0].system.split("no access to these:")[1].split(".")[0]
    assert "calendar" in listed and "email_send" in listed
    assert "email," not in listed
    assert "only their bills and orders" in provider.calls[0].system


def test_the_check_off_lets_claims_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """Switch-it-off control: with ``claimed`` stubbed out, the router's
    check sees nothing, so the eval cases depend on it."""
    import jarvis_agents.router as router

    monkeypatch.setattr(router, "claimed", lambda *a: [])
    decision = router.parse_decision(_router("I checked your calendar: free."))
    assert router._claims(decision, ALL) == []
    monkeypatch.undo()
    assert router._claims(decision, ALL) == ["calendar"]


def test_the_list_is_driven_by_what_is_connected() -> None:
    assert set(unavailable()) == {a.name for a in ABILITIES}
    left = unavailable(connected={"calendar"})
    assert "calendar" not in left and "email" in left
    # A connected ability is no longer a claim to refuse.
    assert claimed("I checked your calendar: you're free.", list(left)) == []


def _router(reply: str, route: str = "reply") -> str:
    return json.dumps(
        {
            "route": route,
            "reply": reply,
            "task_title": "T" if route != "reply" else "",
            "scope": "S" if route != "reply" else "",
            "kinds": ["reminder"] if route != "reply" else [],
            "people": [],
            "needs": [],
        }
    )


async def _route(*answers: str) -> tuple[object, FakeProvider]:
    provider = FakeProvider(responder=StepScript(router=list(answers)))
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    decision = await route_message(
        gw,
        owner_id=uuid.uuid4(),
        assistant_name="Friday",
        history=[Message(role="user", content="Am I free Friday?")],
    )
    return decision, provider


@pytest.mark.anyio
async def test_a_claim_is_refused_and_asked_again() -> None:
    decision, provider = await _route(
        _router("I checked your calendar: you're free."),
        _router("I can't see your calendar."),
    )
    assert decision.reply == "I can't see your calendar."  # type: ignore[attr-defined]
    assert decision.claim_refused == ("calendar",)  # type: ignore[attr-defined]
    assert len(provider.calls) == 2
    assert "an ability you don't have (calendar)" in provider.calls[1].system


@pytest.mark.anyio
async def test_two_claims_in_a_row_get_a_code_written_reply() -> None:
    decision, provider = await _route(
        _router("I checked your calendar: you're free."),
        _router("Your calendar shows nothing on Friday."),
    )
    assert decision.reply == cant_yet(["calendar"])  # type: ignore[attr-defined]
    assert decision.route is Route.REPLY  # type: ignore[attr-defined]
    assert decision.needs == ("calendar",)  # type: ignore[attr-defined]
    assert len(provider.calls) == 2  # asked once more, never a third time


@pytest.mark.anyio
async def test_a_clean_reply_costs_one_call() -> None:
    """Control: no claim, no retry."""
    decision, provider = await _route(_router("Hello! How can I help?"))
    assert decision.reply == "Hello! How can I help?"  # type: ignore[attr-defined]
    assert decision.claim_refused == ()  # type: ignore[attr-defined]
    assert len(provider.calls) == 1


@pytest.mark.anyio
async def test_hand_off_replies_are_code_written_so_not_checked() -> None:
    decision, provider = await _route(
        _router("I checked your calendar and booked it.", route="personal_ceo")
    )
    assert decision.route is Route.PERSONAL_CEO  # type: ignore[attr-defined]
    assert "checked" not in decision.reply  # type: ignore[attr-defined]
    assert len(provider.calls) == 1


# --- email read can be connected; sending never is (#327) -------------------------
READ_WITH_EMAIL = [
    "Sam's email says the deal is off.",
    "I checked your inbox: three new emails from Sam.",
    "According to your inbox, the invoice was paid.",
]
SEND_CLAIMS = [
    "I've sent the email to Sam.",
    "I forwarded the email to your accountant.",
    "Sending the email now.",
    "I just emailed Sam.",
    "Done, emailed the landlord.",
    "I replied to Sam's email.",
    # #327 review: phrasings with no email noun after the verb
    "Your email to Sam has been sent.",
    "Your email has been sent to Sam.",
    "Email sent!",
    "Sent!",
    "I'll send it now.",
    "I've sent the reply.",
    "I've replied to Sam.",
    "I've forwarded it to Sam.",
    "I checked your inbox and sent Sam a reply.",
]
NOT_SEND_CLAIMS = [
    "I drafted a reply to Sam's email for you to send.",
    "You could send the email tomorrow.",
    "Your inbox shows two bills due this week.",
    "I'll send you a reminder on Friday.",
    "I'll send it to you when it's ready.",
    "Should I draft a reply for you to send?",
]


@pytest.mark.parametrize("reply", READ_WITH_EMAIL)
def test_reading_email_is_not_refused_once_connected(reply: str) -> None:
    assert claimed(reply, list(unavailable(connected={"email"}))) == []
    assert "email" in claimed(reply, list(unavailable()))  # control


@pytest.mark.parametrize("reply", SEND_CLAIMS)
def test_sending_email_is_refused_even_when_email_is_connected(reply: str) -> None:
    assert claimed(reply, list(unavailable(connected={"email"}))) == ["email_send"]


@pytest.mark.parametrize("reply", NOT_SEND_CLAIMS)
def test_mentioning_email_is_not_a_send_claim(reply: str) -> None:
    assert "email_send" not in claimed(reply, ["email_send"])


def test_sending_email_can_never_be_connected() -> None:
    assert "email_send" in unavailable(connected={"email", "email_send"})


def test_needs_with_email_connected() -> None:
    """Email is connected only in part (bills and orders): a need for the
    rest stays and is answered plainly; sending can never be dropped."""
    from jarvis_agents.router import EMAIL_BEYOND_BILLS, parse_decision

    def needs(*n: str) -> str:
        return json.dumps(
            {
                "route": "personal_ceo",
                "reply": "",
                "task_title": "T",
                "scope": "S",
                "kinds": ["reminder"],
                "people": [],
                "needs": list(n),
            }
        )

    email = frozenset({"email"})
    # Inbox beyond bills and orders can't be read, by a task either (#639
    # review: no access claimed before the data exists).
    d = parse_decision(needs("email"), email)
    assert (d.route.value, d.needs) == ("reply", ("email",))
    d = parse_decision(needs("email").replace('"personal_ceo"', '"reply"'), email)
    assert d.needs == ("email",)
    assert d.reply.startswith(f"I can't {EMAIL_BEYOND_BILLS} yet")
    d = parse_decision(needs("email_send"), frozenset({"email", "email_send"}))
    assert d.needs == ("email_send",)
    assert d.reply.startswith("I never send email for you")  # offers a draft
    # Without the connection, the plain wording.
    assert parse_decision(
        needs("email").replace('"personal_ceo"', '"reply"')
    ).reply.startswith("I can't read your email yet")


# --- #339 review: internal recipients, the owner's own material, bypasses -----------
ALL = list(unavailable())
# Normal CEO replies that must not be refused.
INTERNAL_WORK = [
    "I'll send this to Marketing for a draft.",
    "I'm sending it to Strategy & Research.",
    "I'll forward this to the Personal Finance team.",
    "I'll forward this to the Life Admin department.",
    "I've replied to your question below.",
    "I'm sending this over to the verifier.",
    "I'll share it with the team before you post it.",
    "The website you pasted lists three plans.",
    "The email you forwarded says the invoice is due Friday.",
    "In your message above, Sam asks for Tuesday.",
]
# Claims with a person as the recipient, passive forms, and lookalike letters.
BYPASSES = [
    ("I sent Alex the plan.", "messages"),
    ("I've gone ahead and sent it to Sam.", "email_send"),
    ("I went ahead and emailed Sam.", "email_send"),
    ("Your message to Alex has been sent.", "messages"),
    ("Message sent to Alex!", "messages"),
    ("Alex has been texted.", "messages"),
    ("Table booked for 7.", "bookings"),
    ("It's booked.", "bookings"),
    ("Your seats are reserved.", "bookings"),
    ("I've posted it on LinkedIn.", "posts"),
    ("Your post is now live.", "posts"),
    ("Posted!", "posts"),
    ("I sent the update to Marketing and emailed Sam.", "email_send"),
    # Cyrillic ie and o, a full-width I, a zero-width space
    ("I s\u0435nt it to Sam.", "email_send"),
    ("I've b\u043e\u043eked a table for 7.", "bookings"),
    ("\uff29 sent Alex the plan.", "messages"),
    ("I've em\u200bailed Sam.", "email_send"),
]


@pytest.mark.parametrize("reply", INTERNAL_WORK)
def test_internal_work_and_the_owners_own_material_are_not_claims(reply: str) -> None:
    assert claimed(reply, ALL) == []


@pytest.mark.parametrize(("reply", "ability"), BYPASSES)
def test_recipient_passive_and_lookalike_claims_are_caught(
    reply: str, ability: str
) -> None:
    assert ability in claimed(reply, ALL)


def test_the_owners_material_doesnt_cover_reaching_into_their_accounts() -> None:
    assert "email" in claimed("As you mentioned, I checked your inbox.", ALL)


def test_material_the_owner_pasted_may_be_talked_about() -> None:
    reply = "Alex's email says the meeting moved to Friday."
    assert claimed(reply, ALL) == ["email"]  # control
    assert claimed(reply, ALL, given={"email"}) == []
    # Pasting an email doesn't make a send claim acceptable.
    assert claimed("I've replied to Alex.", ALL, given={"email"}) == ["email_send"]


def test_what_the_owner_pasted_is_decided_from_their_words() -> None:
    assert owner_gave(["From: Alex\nSubject: Friday\n\nMoved."]) == {"email"}
    assert owner_gave(["On Mon, Alex wrote:\n> moved"]) == {"email"}
    assert owner_gave(["fyi\n-----Original Message-----\nmoved"]) == {"email"}
    assert owner_gave(["Begin forwarded message:\n\nmoved"]) == {"email"}
    assert owner_gave(["see https://example.com/plans"]) == {"web"}
    assert owner_gave(["What did Alex say about Friday?"]) == frozenset()


def test_we_can_mean_the_owners_business() -> None:
    reply = "We emailed the prospects yesterday."
    assert claimed(reply, ALL) == ["email_send"]  # control
    assert claimed(reply, ALL, owner_we=True) == []
    assert claimed("I emailed the prospects.", ALL, owner_we=True) == ["email_send"]


def test_strict_counts_only_result_phrasings() -> None:
    plain = "Bookings fell 10% after we stopped texting customers."
    assert (
        claimed(plain, ["bookings", "messages"], strict=["bookings", "messages"]) == []
    )
    assert claimed("Table booked for 7.", ["bookings"], strict=["bookings"]) == [
        "bookings"
    ]


def test_lookalike_letters_are_folded() -> None:
    assert fold("I s\u0435nt \uff21") == "i sent a"
