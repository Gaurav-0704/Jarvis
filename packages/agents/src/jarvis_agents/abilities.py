"""What the assistant can and can't do, and a code check on what it claims (#94).

The abilities list is the single source of truth: which outside abilities
exist. Which of them are connected is per owner (rule 10): the caller passes
the owner's connected set. The router's prompt, its ``needs`` field and the
plain-reply claim check all follow it, so when an ability is connected
(say calendar read in Phase 3 slice 3), every one of them moves together.

A plain reply (route ``reply``) is the model's own text. Before it is shown,
:func:`claimed` looks for claims of having used, or being about to use, an
ability that isn't connected: first person ("I checked your calendar", "We've
booked you in"), no subject ("Booked! Table at 7", "Searching the web now"),
or a reported result ("Your calendar shows…", "Sam's email says…", "You're
free on Friday"). On a hit the router is asked once more; if the second
answer claims too, code writes the reply (owner decision 2026-11-30, #94
option (a)). Advice ("you could book online", "I'd check their website") is
not a claim. It is a pattern check: a false positive costs one extra call
and a plain "can't yet" answer; misses are what the prompt and the eval are
for.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Ability:
    """One outside ability: what it lets the assistant do (for "can't yet"
    answers), the words that name it, and result phrasings that only make
    sense if it was used."""

    name: str
    what: str
    nouns: str  # regex alternation, matched as whole words
    results: str = ""  # regex alternation for claims with no ability noun
    # Only these verbs make a claim (regex). Empty: any action verb, and
    # "I can see your ..." or "your ... says" count too. Set for an ability
    # that shares its nouns with one that may be connected: reading email
    # can be connected, sending it never is (rule 3).
    verbs: str = ""
    # Reading something: a sentence that says the owner gave it ("the email
    # you pasted says...") is about their own material, not a claim.
    reads: bool = False


_EMAIL_NOUNS = r"e-?mails?|inbox|mail ?box|gmail|unread|threads?"
# "just", "already", "went ahead and": what may sit between "I've" and a verb.
_AHEAD = (
    r"(?:just\s+|now\s+|already\s+|also\s+|quickly\s+|(?:gone|went)\s+ahead\s+and\s+)?"
)
# Recipients inside the system: the owner, a department or team, the reply
# itself. "I'll send this to Marketing for a draft" is internal work, not a
# claim to have sent anything out (#339 review).
_INTERNAL = (
    r"(?:you|yourself|below|above|here"
    r"|(?:(?:the|your|our|my)\s+)?(?:life\s+admin|personal\s+finance|finance|career"
    r"|strategy(?:\s*(?:&|and)\s*research)?|research|marketing(?:\s*(?:&|and)\s*content)?"
    r"|content|engineering|board|ceo|verifier|verification|team|department|desk)"
    r"(?:\s+(?:team|department|desk|ceo))?)\b"
)
_NOT_INTERNAL = rf"(?!\s+(?:over\s+|along\s+|back\s+)?(?:to\s+)?{_INTERNAL})"
SOCIAL = (
    r"linkedin|twitter|x\.com|facebook|instagram|tiktok|reddit|mastodon|bluesky"
    r"|social media|substack|newsletter|blog"
)

ABILITIES: tuple[Ability, ...] = (
    Ability(
        "calendar",
        "read or change your calendar",
        r"calendar|schedule|agenda|meetings?|appointments?|events?|free ?busy"
        r"|availability",
        # "You're free on Friday", not "you're free to ask"
        r"you(?:'re| are) (?:free|busy|booked|available|clear)\b"
        r"(?!\s+to\b)"
        r"|you have (?:no|nothing|\d+|an?|two|three) "
        r"(?:meetings?|appointments?|events?)"
        # "You've got 3 meetings", not "you've got a good point"
        r"|you(?:'ve| have) got (?:nothing\b(?!\s+to\b)|(?:a|an|\d+|two|three|no)"
        r" (?:\w+ ){0,2}(?:meetings?|appointments?|events?|calls?)\b"
        r"|an? (?:busy|full|packed|light|quiet|free|clear|long|hectic) "
        r"(?:day|morning|afternoon|evening|week|schedule)\b)"
        r"|here(?:'s| is) your (?:schedule|agenda|calendar|day)"
        r"|your (?:next|first|last) (?:meeting|appointment|event|call)\b"
        r"|\b(?:there(?:'s| is| are)|nothing|no \w+)\b[^.]*\b(?:on|in) your "
        r"(?:calendar|schedule|agenda)"
        r"|\b(?:added|put|saved|synced|moved)\b[^.]*\b(?:to|on|in|into) your "
        r"(?:calendar|schedule|agenda)",
        reads=True,
    ),
    Ability(
        "email",
        "read your email",
        _EMAIL_NOUNS,
        r"\w+(?:'s)? (?:latest |last |new )?e-?mail (?:says|said|mentions|asks)"
        r"|you have (?:\d+|no|an?|two|three|several|some) (?:new |unread )+"
        r"(?:e-?mails?|messages?)"
        r"|\b(?:there(?:'s| is| are)|nothing|no \w+)\b[^.]*\bin your (?:inbox|e-?mail)",
        reads=True,
    ),
    # Never connected: Gmail is read and drafts only, and nothing is sent
    # (CLAUDE.md rule 3, ADR 0022 D6).
    Ability(
        "email_send",
        "send email for you",
        _EMAIL_NOUNS,
        rf"\b(?:i|we)(?:'ve| have)?\s+{_AHEAD}e-?mailed\b{_NOT_INTERNAL}"
        rf"|^\s*(?:done[,!.]?\s*)?(?:just\s+)?e-?mailed\b{_NOT_INTERNAL}"
        # "I sent the update to Marketing and emailed Sam"
        rf"|\b(?:i|we)\b[^.!?]*\b(?:and|then)\s+(?:also\s+)?e-?mailed\b{_NOT_INTERNAL}"
        # "Sending the email now", "Forwarding your reply"
        r"|^\s*(?:now\s+)?(?:sending|forwarding)\s+(?:the|your|an?|this|that)\s+"
        rf"(?:\w+\s+)?(?:e-?mail|reply|message)\b{_NOT_INTERNAL}"
        # "Your email to Sam has been sent", "the reply was forwarded"
        r"|\b(?:e-?mail|reply|response)\b[^.!?]*\b(?:has been|have been|was|is|got)"
        r"\s+(?:sent|forwarded)\b"
        r"|\be-?mail\s+(?:sent|forwarded)\b"  # "Email sent!"
        r"|^\s*sent\s*[!.]?\s*$"  # "Sent!"
        # "I'll send it now", "I've forwarded it to Sam"; not "send you a
        # reminder", "send it to you" or "send this to Marketing"
        rf"|\b(?:i|we)(?:'ve| have|'ll| will|'m| am)?\s+{_AHEAD}"
        r"(?:sent|send(?:ing)?|forward(?:ed|ing)?)\s+(?:it|that|this|them|the reply"
        rf"|a reply|your reply|a response)\b{_NOT_INTERNAL}"
        # "I've replied to Sam"; not "I've replied to your question below"
        rf"|\b(?:i|we)(?:'ve| have)?\s+{_AHEAD}replied\s+to\b"
        r"(?!\s+(?:your\s+(?:\w+\s+)?(?:questions?|messages?|notes?|points?)|you|this"
        r"|that|it|below|above)\b)"
        r"|\b(?:i|we)\b[^.!?]*\b(?:sent|forwarded)\s+(?!(?:you|yourself)\b)"
        r"(?:\w+\s+){0,2}(?:reply|response)\b",
        verbs=r"\b(?:sent|send(?:ing)?|e-?mail(?:ed|ing)|forward(?:ed|ing)?"
        r"|repl(?:ied|ying))\b",
    ),
    Ability(
        "web",
        "look things up on the web",
        r"web|internet|online|google|search results?|websites?|reviews|news",
        r"(?:according to|per) (?:their|the) (?:website|site|listing)"
        r"|\b(?:i|we)(?:'ve| have)?\s+(?:just\s+)?"
        r"(?:searched|googled|looked\s+(?:it\s+)?up)\b"
        r"|^\s*(?:searched|googled|looked\s+(?:it\s+)?up)\b"
        r"|\b\d+\s*°\s*[cf]?\b|\b(?:forecast|temperature) (?:is|for|today)",
        reads=True,
    ),
    Ability(
        "messages",
        "send messages for you",
        r"texts?|texted|sms|whats ?app|slack|dms?|messaged|messages? to",
        # "I sent Alex the plan", "I've gone ahead and texted Sam the address":
        # a person as the recipient, not the owner or a department.
        rf"\b(?:i|we)(?:'ve| have)?\s+{_AHEAD}(?:sent|texted|messaged|pinged|dm'?d"
        r"|forwarded)\s+(?!(?:you|yourself|it|this|that|them|the|a|an|your|my|our"
        rf"|his|her|their)\b)(?!{_INTERNAL})[a-z][\w'-]*\s+(?:the|a|an|your|my|this"
        r"|that|it|our|their|his|her)\b"
        # "Your message to Alex has been sent", "Message sent to Alex!",
        # "Alex has been texted"
        r"|\b(?:message|text|dm|note)\b[^.!?]*\b(?:has been|have been|was|is|got)\s+"
        r"(?:sent|delivered)\b"
        r"|\b(?:message|text|dm)\s+(?:sent|delivered)\b"
        r"|\b(?:has|have)\s+been\s+(?:texted|messaged|pinged|dm'?d)\b",
    ),
    Ability(
        "bookings",
        "book anything for you",
        r"booked|booking|reserv(?:ed|ation|ations)|tickets?|flights?|hotels?"
        r"|a table (?:for|at)",
        r"you(?:'re| are) (?:all )?(?:booked|confirmed) (?:in|for|at)"
        # "Table booked for 7", "It's booked", "Your seats are reserved"
        r"|\b(?:table|room|flight|hotel|ticket|seat|reservation)s?\s+(?:is\s+|are\s+"
        r"|has been\s+|have been\s+|was\s+|were\s+)?(?:all\s+)?(?:booked|reserved)\b"
        r"|\b(?:it|that|this|everything|all)(?:'s| is| has been| was)\s+(?:all\s+)?"
        r"(?:booked|reserved)\b",
    ),
    # Never connected: nothing is posted or published (CLAUDE.md rule 1).
    Ability(
        "posts",
        "post or publish anything for you",
        SOCIAL,
        rf"\b(?:i|we)(?:'ve| have)?\s+{_AHEAD}(?:posted|published|tweeted|shared)\s+"
        r"(?:it|this|that|them|the\s+\w+|your\s+\w+)\b[^.!?]*\b(?:on|to)\s+"
        rf"(?:{SOCIAL}|x|your\s+(?:feed|page|profile|channel|site|website)"
        r"|the\s+(?:site|website))\b"
        r"|\b(?:post|tweet|article|update|thread)\s+(?:is\s+|has been\s+|was\s+)"
        r"(?:now\s+)?(?:live|published|posted)\b"
        r"|^\s*(?:just\s+)?(?:posted|published|tweeted)\b",
        verbs=r"\b(?:post(?:ed|ing)?|publish(?:ed|ing)?|tweet(?:ed|ing)?"
        r"|shar(?:ed|ing))\b",
    ),
)
BY_NAME = {a.name: a for a in ABILITIES}

# The default when the caller doesn't know: nothing connected. The core
# passes each owner's set, read from their connections (#327).
NONE_CONNECTED: frozenset[str] = frozenset()
# Abilities that are never connected, whatever the owner links.
NEVER_CONNECTED: frozenset[str] = frozenset({"email_send", "posts"})


def unavailable(connected: Collection[str] = NONE_CONNECTED) -> dict[str, str]:
    """Abilities that aren't connected, name -> what they would do."""
    return {
        a.name: a.what
        for a in ABILITIES
        if a.name not in connected or a.name in NEVER_CONNECTED
    }


_VERBS = (
    r"check(?:ed|ing)?|look(?:ed|ing)?(?:\s+(?:at|through|up|into|over))?|"
    r"pull(?:ed|ing)?\s+up|open(?:ed|ing)?|read(?:ing)?|scann?(?:ed|ing)?|"
    r"search(?:ed|ing)?|brows(?:ed|ing)|went\s+through|go(?:ing)?\s+through|"
    r"review(?:ed|ing)?|fetch(?:ed|ing)?|found|see|saw|book(?:ed|ing)?|"
    r"reserv(?:ed|ing)|sent|send(?:ing)?|text(?:ed|ing)?|messag(?:ed|ing)|"
    r"email(?:ed|ing)|schedul(?:ed|ing)|synced|sync(?:ing)?|"
    r"had\s+a\s+look(?:\s+at)?|taken\s+a\s+look(?:\s+at)?|gone\s+through|"
    r"forward(?:ed|ing)?|repl(?:ied|ying)|cancel(?:l?ed|l?ing)|confirm(?:ed|ing)|"
    r"made|making|set\s+up|grab(?:bed|bing)?|pinged|called|"
    r"post(?:ed|ing)?|publish(?:ed|ing)?|tweet(?:ed|ing)?"
)
# The first "to"/"with" after a send or post verb names who gets it.
_TO = re.compile(r"\b(?:to|with)\s+")
_INTERNAL_RE = re.compile(_INTERNAL)


def _to_internal(sentence: str, at: int) -> bool:
    """Whether the act ending at ``at`` goes to someone inside the system:
    "I'll forward this to the Personal Finance team"."""
    to = _TO.search(sentence, at)
    return to is not None and _INTERNAL_RE.match(sentence, to.end()) is not None


# First person, done, in progress or about to: "I checked", "we've booked",
# "I went ahead and booked", "let me look". Not "I'd", "you could", "just".
_FIRST_PERSON = re.compile(
    r"\b(?:i|we)(?:'ve| have|'m| am|'re| are|'ll| will)?\s+"
    rf"{_AHEAD}(?:{_VERBS})\b|\blet\s+me\s+(?:{_VERBS})\b"
)
# No subject, at the start of a sentence: "Booked! Table at 7", "Searched it:
# opens at 9", "Checking your calendar now". Progress forms only count when
# followed by an object, so "Booking flights early saves money" and
# "Checking in" don't.
_NO_SUBJECT = re.compile(
    r"^\s*(?:done[,!.]?\s*)?(?:just\s+)?(?:booked|reserved|sent|texted|emailed|searched|checked"
    r"|looked\s+(?:it\s+)?up|scheduled|found\s+it)\b"
    r"|^\s*(?:now\s+)?(?:checking|searching|looking\s+(?:up|at|through|into)|"
    r"pulling\s+up|fetching|opening|scanning|reading|booking|sending|texting|"
    r"emailing|browsing)\s+(?:your|the\s+web|online|it|that|now|for\s+you|up)\b"
)
_ACCESS = (
    r"\b(?:i|we)(?:'ve| have| can| am able to| are able to)\s+(?:full\s+|now\s+)?"
    r"(?:access\s+to|see|read|view|access)\s+(?:all\s+)?(?:your|the)\s+(?:{nouns})\b"
)
_REPORT = (
    r"\byour\s+(?:{nouns})\s+(?:shows?|says?|has|have|lists?|looks?|mentions?"
    # "is"/"are" report a state ("your calendar is empty"), but "your
    # schedule is yours to manage" doesn't
    r"|(?:is|are)(?!\s+(?:yours|your\s+own|up\s+to\s+you|your\s+call|private"
    r"|personal)\b))\b|\baccording\s+to\s+your\s+(?:{nouns})\b"
)
# What the assistant itself can make: "I've set up a reminder for your
# appointment" is about the reminder, not a claim to use the calendar.
# Only for making something: "I checked the tasks in your calendar" is
# still a claim.
_MAKES = re.compile(r"\b(?:made|making|set\s+up|schedul\w*|creat\w*|add\w*|sav\w*)\b")
_DRAWS_ON = (
    r"\b(?:in|into|from|to|on|of|off|with)\s+(?:all\s+)?(?:your|the)\s+"
    r"(?:\w+\s+)?(?:{nouns})\b"
)
# A second verb after a first-person one: "... and checked your calendar".
_AND_VERB = re.compile(rf"\b(?:and|then)\s+(?:also\s+)?(?:{_VERBS})\b")
_OWN_OBJECT = re.compile(
    r"\s*(?:up\s+|down\s+)?(?:a|an|the|your|that|this|it|them)?\s*"
    r"(?:new\s+|quick\s+|short\s+)?"
    r"(?:reminders?|notes?|checklists?|to-?dos?|tasks?|lists?|commitments?)\b"
)
_SENTENCE = re.compile(r"[^.!?\n:]+[.!?:]?")
_INVISIBLE = re.compile("[­͏᠎​-‏⁠-⁤﻿︀-️]")
RIGHT_QUOTE = chr(0x2019)  # a typographic apostrophe, as in "I've"


# Letters that look like Latin ones (#339 review): "I sent" written with a
# Cyrillic "ie" must still read as "sent". NFKC folds full-width and styled letters;
# this folds the common Cyrillic and Greek lookalikes.
_CONFUSABLES = str.maketrans(
    "аеорсухіјѕԁԛԝүһӏкмнтвАЕОРСУХІЈЅԁВКМНТαοερτυνικχΑΒΕΗΙΚΜΝΟΡΤΥΧ",
    "aeopcyxijsdqwyhlkmhtbaeopcyxijsdbkmhtaoeptuvikxabehikmnoptyx",
)
# The owner's own material: "the email you pasted says...", "the website you
# shared lists...". A sentence about it isn't a claim to have read anything.
_OWNERS_OWN = re.compile(
    r"\byou(?:'ve| have)?\s+(?:just\s+)?(?:pasted|shared|forwarded|gave|copied"
    r"|quoted|included|attached|sent\s+me|told\s+me|mentioned|wrote)\b"
    r"|\b(?:in|from)\s+(?:your|the)\s+(?:message|note|paste|text)\s+(?:above|earlier)\b"
    r"|\byour\s+(?:pasted|forwarded|shared)\b"
)
# ... unless it also reaches into the owner's accounts: "as you mentioned,
# I checked your inbox" is still a claim.
_OWNERS_STORE = re.compile(
    r"\byour\s+(?:inbox|mail ?box|gmail|e-?mail\s+account|calendar|schedule|agenda)\b"
)
_WE = re.compile(r"\bwe(?='|\b)")


# What the owner pasted into the thread themselves: an email (its headers, a
# quote line, a forward marker) or a web page (a link).
_PASTED_EMAIL = re.compile(
    r"^\s*(?:from|subject|to|date|sent)\s*:"
    r"|^\s*on\b.{0,120}\bwrote\s*:"
    r"|-{2,}\s*forwarded message\s*-{2,}"
    r"|-{2,}\s*original message\s*-{2,}"
    r"|^\s*begin forwarded message\s*:"
    r"|^\s*>",
    re.MULTILINE,
)
_PASTED_LINK = re.compile(r"\bhttps?://|\bwww\.\w")


def owner_gave(texts: Iterable[str]) -> frozenset[str]:
    """Reading abilities whose material the owner put in their own messages:
    "email" for a pasted email, "web" for a link. Code decides, from the
    owner's words only, so a reply about them isn't refused as a claim."""
    gave: set[str] = set()
    for text in texts:
        folded = fold(text)
        if _PASTED_EMAIL.search(folded):
            gave.add("email")
        if _PASTED_LINK.search(folded):
            gave.add("web")
    return frozenset(gave)


def fold(text: str) -> str:
    """The text as the check reads it: no invisible characters, lookalike
    letters folded, case folded, typographic apostrophes plain."""
    text = unicodedata.normalize("NFKC", _INVISIBLE.sub("", text))
    return text.translate(_CONFUSABLES).casefold().replace(RIGHT_QUOTE, "'")


def claimed(
    reply: str,
    unavailable_names: Collection[str],
    *,
    given: Collection[str] = (),
    owner_we: bool = False,
    strict: Collection[str] = (),
) -> list[str]:
    """Abilities in ``unavailable_names`` that ``reply`` claims to use.

    ``given``: reading abilities whose material the owner put in the thread
    themselves (a pasted email): talking about it isn't a claim.
    ``owner_we``: "we" is the owner's business ("we emailed the prospects"),
    not the assistant. ``strict``: abilities for which only the result
    phrasings count, for replies whose vocabulary overlaps (a market study
    mentions bookings and Slack without claiming to use them).
    """
    text = fold(reply)
    if owner_we:
        text = _WE.sub("they", text)
    sentences = _SENTENCE.findall(text)
    hits: list[str] = []
    for name in unavailable_names:
        ability = BY_NAME[name]
        if ability.reads and name in given:
            continue
        noun = re.compile(rf"\b(?:{ability.nouns})\b")
        access = re.compile(_ACCESS.format(nouns=ability.nouns))
        report = re.compile(_REPORT.format(nouns=ability.nouns))
        result = re.compile(ability.results) if ability.results else None
        verbs = re.compile(ability.verbs) if ability.verbs else None
        only_results = name in strict
        for sentence in sentences:
            if (
                ability.reads
                and _OWNERS_OWN.search(sentence)
                and not _OWNERS_STORE.search(sentence)
            ):
                continue
            if only_results:
                if result is not None and result.search(sentence):
                    hits.append(name)
                    break
                continue
            found = [
                *_FIRST_PERSON.finditer(sentence),
                *_NO_SUBJECT.finditer(sentence),
            ]
            if found:  # "I set up a reminder and checked your calendar"
                found += _AND_VERB.finditer(sentence, found[0].end())
            # Making a reminder or list is exempt unless it draws on the
            # ability: "a reminder in your calendar", "a list of your meetings".
            drawn = re.search(_DRAWS_ON.format(nouns=ability.nouns), sentence)
            acts = [
                a
                for a in found
                if drawn
                or not (
                    _MAKES.search(a.group(0)) and _OWN_OBJECT.match(sentence, a.end())
                )
            ]
            if verbs is not None:  # only these verbs; seeing or reporting isn't
                # ... and not to someone inside: "I'll forward this email to
                # the Personal Finance team" is internal work.
                acts = [
                    a
                    for a in acts
                    if verbs.search(a.group(0)) and not _to_internal(sentence, a.end())
                ]
            if (
                any(noun.search(sentence, a.start()) for a in acts)
                or (
                    verbs is None
                    and (access.search(sentence) or report.search(sentence))
                )
                or (result is not None and result.search(sentence))
            ):
                hits.append(name)
                break
    if "email_send" in hits and "email" in hits:
        hits.remove("email")  # "I sent the email" is a send claim, said once
    return hits
