"""Ability claims in plain replies (#94): the check, and the router's retry."""

from __future__ import annotations

import json
import uuid

import pytest

from jarvis_agents.abilities import ABILITIES, claimed, unavailable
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
async def test_a_connected_ability_is_not_refused() -> None:
    """Rule 10: the connected set is per owner, passed by the caller."""
    provider = FakeProvider(
        responder=StepScript(router=[_router("Your calendar shows a free Friday.")])
    )
    gw = Gateway(RoleModels(models=DEFAULT_MODELS), provider, FakeSpendGuard())
    decision = await route_message(
        gw,
        owner_id=uuid.uuid4(),
        assistant_name="Friday",
        history=[Message(role="user", content="Am I free Friday?")],
        connected=frozenset({"calendar"}),
    )
    assert decision.reply == "Your calendar shows a free Friday."
    assert len(provider.calls) == 1
    listed = provider.calls[0].system.split("no access to these:")[1].split(".")[0]
    assert "calendar" not in listed and "email" in listed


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
