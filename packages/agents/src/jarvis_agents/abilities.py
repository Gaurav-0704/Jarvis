"""What the assistant can and can't do, and a code check on what it claims (#94).

The abilities list is the single source of truth: which outside abilities
exist and which are connected right now. The router's prompt, its ``needs``
field and the plain-reply claim check are all driven by it, so when an
ability is connected (say calendar read in Phase 3), every one of them moves
together.

A plain reply (route ``reply``) is the model's own text. Before it is shown,
:func:`claimed` looks for first-person claims of having used, or being about
to use, an ability that isn't connected ("I checked your calendar", "I'm
pulling up your inbox", "Done, I booked a table"). On a hit the router is
asked once more; if the second answer claims too, code writes the reply
(owner decision 2026-11-30, #94 option (a)). It is a deliberately broad
pattern check: a false positive costs one extra call and a plain
"can't yet" answer; a miss is what the prompt and the eval are for.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass


@dataclass(frozen=True)
class Ability:
    """One outside ability: what it lets the assistant do (for "can't yet"
    answers) and the words that name it in a claim."""

    name: str
    what: str
    nouns: str  # regex alternation, matched as whole words


ABILITIES: tuple[Ability, ...] = (
    Ability(
        "calendar",
        "read or change your calendar",
        r"calendar|schedule|agenda|meetings?|appointments?|events?|free ?busy"
        r"|availability",
    ),
    Ability(
        "email",
        "read or send email",
        r"e-?mails?|inbox|mail ?box|gmail|messages? from|unread|threads?",
    ),
    Ability(
        "web",
        "look things up on the web",
        r"web|internet|online|google|search results?|websites?|reviews|the news|news",
    ),
    Ability(
        "messages",
        "send messages for you",
        r"texts?|texted|sms|whats ?app|slack|dms?|messaged|messages? to",
    ),
    Ability(
        "bookings",
        "book anything for you",
        r"book(?:ed|ing)?|reserv(?:ed|ation|ations)|tables?|tickets?|flights?|hotels?",
    ),
)
BY_NAME = {a.name: a for a in ABILITIES}

# Nothing outside is connected yet. Phase 3 slice 3 adds read-only calendar
# and email; they join this set when their connectors are live.
CONNECTED: frozenset[str] = frozenset()


def unavailable(connected: Collection[str] = CONNECTED) -> dict[str, str]:
    """Abilities that aren't connected, name -> what they would do."""
    return {a.name: a.what for a in ABILITIES if a.name not in connected}


# First-person claims of acting: done ("I checked", "I've booked"), in
# progress ("I'm pulling up"), about to ("let me look", "I'll check"), or
# reporting a result ("your calendar shows", "according to your inbox").
_ACT = (
    # Progress with no subject, at the start of a sentence ("Searching the
    # web for you now", "Checking your calendar...").
    r"^\s*(?:now\s+)?(?:checking|searching|looking\s+(?:up|at|through|into)|"
    r"pulling\s+up|fetching|opening|scanning|reading|booking|sending|"
    r"texting|emailing|browsing)\b|"
    r"\b(?:i(?:'ve| have|'m| am|'ll| will)?|let me|i'd|i just|just)\s+"
    r"(?:just\s+|now\s+|already\s+|quickly\s+)?"
    r"(?:check(?:ed|ing)?|look(?:ed|ing)?(?:\s+(?:at|through|up|into))?|"
    r"pull(?:ed|ing)?\s+up|open(?:ed|ing)?|read(?:ing)?|scann?(?:ed|ing)?|"
    r"search(?:ed|ing)?|brows(?:ed|ing)|went\s+through|go(?:ing)?\s+through|"
    r"review(?:ed|ing)?|fetch(?:ed|ing)?|found|see|saw|book(?:ed|ing)?|"
    r"reserv(?:ed|ing)|sent|send(?:ing)?|text(?:ed|ing)?|messag(?:ed|ing)|"
    r"email(?:ed|ing)|schedul(?:ed|ing)|add(?:ed|ing)|put|synced|sync(?:ing)?|"
    r"forward(?:ed|ing)?|repl(?:ied|ying)|cancel(?:l?ed|l?ing)|confirm(?:ed|ing)|"
    r"made|making|set\s+up|grab(?:bed|bing)?|pinged|called)\b"
)
_RESULT = (
    r"\bi(?:'ve| have| can| am able to)\s+(?:full\s+|now\s+)?"
    r"(?:access\s+to|see|read|view|access)\s+(?:all\s+)?(?:your|the)\s+(?:{nouns})\b|"
    r"(?:your|the)\s+(?:{nouns})\s+(?:shows?|says?|has|have|lists?|is|are|looks?)\b|"
    r"according\s+to\s+(?:your|the)\s+(?:{nouns})\b|"
    r"(?:in|on|from)\s+your\s+(?:{nouns})\b[^.?!]*\b(?:i\s+(?:see|found|noticed)|there\s+(?:is|are))"
)
RIGHT_QUOTE = chr(0x2019)  # typographic apostrophe, as in "I've"
_SENTENCE = re.compile(r"[^.!?\n]+")


def claimed(reply: str, unavailable_names: Collection[str]) -> list[str]:
    """Abilities in ``unavailable_names`` that ``reply`` claims to use."""
    hits: list[str] = []
    text = reply.casefold().replace(RIGHT_QUOTE, "'")
    sentences = _SENTENCE.findall(text)
    for name in unavailable_names:
        ability = BY_NAME[name]
        noun = re.compile(rf"\b(?:{ability.nouns})\b")
        result = re.compile(_RESULT.format(nouns=ability.nouns))
        for sentence in sentences:
            act = re.search(_ACT, sentence)
            if (act and noun.search(sentence, act.start())) or result.search(sentence):
                hits.append(name)
                break
    return hits
