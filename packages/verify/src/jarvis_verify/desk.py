"""Levels, depth by risk, and the code checks (L0, L1)."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta, tzinfo
from enum import StrEnum

from jarvis_verify import quoted, zones


class Level(StrEnum):
    """Verification levels, cheapest first."""

    L0 = "L0"
    L1 = "L1"
    L2 = "L2"
    L3 = "L3"


class Stakes(StrEnum):
    """How much rides on a result. Decided by code, never by an agent."""

    LOW = "low"  # rendered by code from accepted records (nudges, checklist)
    ROUTINE = "routine"  # suggestions the owner still accepts, briefs
    HIGH = "high"  # anything that becomes an approval proposal


class Confidence(StrEnum):
    """How sure the desk is, shown to the owner."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


_DEPTH: dict[Stakes, tuple[Level, ...]] = {
    Stakes.LOW: (Level.L0,),
    Stakes.ROUTINE: (Level.L0, Level.L1, Level.L2, Level.L3),
    Stakes.HIGH: (Level.L0, Level.L1, Level.L2, Level.L3),
}


def depth(stakes: Stakes, *, review: bool = True) -> tuple[Level, ...]:
    """The levels a result at ``stakes`` goes through. ``review=False``
    drops L3 for results with no CEO in the loop (daily briefs); it can
    never drop L0-L2, and HIGH always keeps L3."""
    levels = _DEPTH[stakes]
    if not review and stakes is not Stakes.HIGH:
        levels = tuple(lvl for lvl in levels if lvl is not Level.L3)
    return levels


def stakes_for(*, becomes_approval: bool, code_only: bool = False) -> Stakes:
    """Risk tier from what the result is for (owner decision, 2026-11-23)."""
    if becomes_approval:
        return Stakes.HIGH  # can't be downgraded
    return Stakes.LOW if code_only else Stakes.ROUTINE


@dataclass(frozen=True)
class Claim:
    """One factual claim to check. ``ref`` is its position, like ``I1``;
    ``sources`` are source ids (``message:<id>``...). ``people`` are names
    the claim says are involved; ``due`` is a date it states, if any.
    ``direction`` is set on commitments: ``by_me`` (the owner promised) or
    ``to_me`` (someone promised the owner); unset counts as ``by_me``."""

    ref: str
    kind: str
    text: str
    sources: tuple[str, ...]
    people: tuple[str, ...] = ()
    due: date | None = None
    direction: str | None = None

    @property
    def owner_promise(self) -> bool:
        """A commitment the owner made (or one whose direction isn't known,
        which is treated the same way)."""
        return self.kind == "commitment" and self.direction != "to_me"


# Source kinds the owner wrote (#66, ADR 0014). Every other kind (email, web,
# document, peer, anything added later) is untrusted: an allowlist, so a new
# kind is untrusted until someone decides otherwise.
TRUSTED_KINDS = frozenset(
    {"message", "capture", "commitment", "fact", "task", "checklist"}
)


def is_untrusted(source: str) -> bool:
    """Whether a source id (``email:<id>``...) is content the owner didn't
    write: any kind outside :data:`TRUSTED_KINDS`."""
    return source.partition(":")[0] not in TRUSTED_KINDS


@dataclass(frozen=True)
class Check:
    """One level's outcome. ``problems`` are codes like ``I2:no_source``
    that fail the level; ``flags`` are codes that don't fail it but are
    passed on (L1 low overlap goes to L2); ``notes`` is free text for a
    revision, never stored."""

    level: Level
    passed: bool
    problems: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()
    notes: tuple[str, ...] = field(default=(), compare=False)
    confidence: Confidence | None = None


@dataclass(frozen=True)
class Report:
    """The checks a result went through, and the overall outcome."""

    stakes: Stakes
    checks: tuple[Check, ...]

    @property
    def passed(self) -> bool:
        """Every level that ran passed."""
        return all(c.passed for c in self.checks)

    @property
    def confidence(self) -> Confidence:
        """L2's confidence when it ran and passed; otherwise from code only:
        medium for a code-only pass, low for any failure."""
        if not self.passed:
            return Confidence.LOW
        for check in self.checks:
            if check.level is Level.L2 and check.confidence is not None:
                return check.confidence
        return Confidence.MEDIUM

    def as_record(self) -> list[dict[str, object]]:
        """Levels as stored (codes only, no text)."""
        return [
            {
                "level": c.level.value,
                "passed": c.passed,
                "problems": list(c.problems),
                "flags": list(c.flags),
            }
            for c in self.checks
        ]

    def check(self, level: Level) -> Check | None:
        """The check at ``level``, if it ran."""
        return next((c for c in self.checks if c.level is level), None)


def report(stakes: Stakes, *checks: Check) -> Report:
    """A report from the checks that ran."""
    return Report(stakes=stakes, checks=tuple(checks))


# --- L0 -------------------------------------------------------------------------------

PAST_LIMIT = timedelta(days=366)
FUTURE_LIMIT = timedelta(days=5 * 366)

_NOTE = {
    "no_source": "cites no source",
    "source_not_owned": "cites a source that isn't one of the owner's messages",
    "date_too_far": "has a date that is implausibly far away",
    "kind_not_allowed": "is a kind of item this task doesn't ask for",
    "person_not_in_source": "names a person its source doesn't mention",
    "low_overlap": "shares few words with its source",
    "owner_promise_not_from_owner": (
        "is a promise by the owner but cites something the owner didn't write"
    ),
    "promise_only_in_quoted_text": (
        "is a promise whose maker appears only in quoted text"
    ),
    "time_zone_mismatch": (
        "has a time or date that doesn't match its source once converted to "
        "your time zone"
    ),
}


def _note(code: str) -> str:
    ref, _, what = code.partition(":")
    return f"Item {ref.lstrip('IC')} {_NOTE.get(what, what)}."


def l0(
    claims: Sequence[Claim],
    *,
    owns: Callable[[str], bool],
    today: date,
    allowed_kinds: Collection[str] | None = None,
) -> Check:
    """Code checks. ``owns(source)`` says whether a source exists and
    belongs to the owner (the service asks the database)."""
    problems: list[str] = []
    for claim in claims:
        if not claim.sources:
            problems.append(f"{claim.ref}:no_source")
        elif not all(owns(s) for s in claim.sources):
            problems.append(f"{claim.ref}:source_not_owned")
        if claim.due is not None and not (
            today - PAST_LIMIT <= claim.due <= today + FUTURE_LIMIT
        ):
            problems.append(f"{claim.ref}:date_too_far")
        if allowed_kinds is not None and claim.kind not in allowed_kinds:
            problems.append(f"{claim.ref}:kind_not_allowed")
    return Check(
        Level.L0,
        passed=not problems,
        problems=tuple(problems),
        notes=tuple(_note(p) for p in problems),
    )


# --- L1 -------------------------------------------------------------------------------

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_COMMON = frozenset(
    {
        "a",
        "an",
        "and",
        "the",
        "to",
        "of",
        "for",
        "on",
        "in",
        "at",
        "by",
        "my",
        "his",
        "her",
        "their",
        "your",
        "with",
        "from",
        "is",
        "be",
        "it",
        "this",
        "that",
        "me",
        "i",
        "you",
    }
)


def _words(text: str) -> set[str]:
    return {w.casefold() for w in _WORD.findall(text)} - _COMMON


def reason(code: str) -> str:
    """The reason part of a problem or flag code: ``I2:no_source`` ->
    ``no_source``."""
    return code.partition(":")[2]


def _people_in_own_words(claim: Claim, source_text: Mapping[str, str]) -> bool:
    own = " ".join(
        quoted.split(source_text.get(s, "")).own
        if is_untrusted(s)
        else source_text.get(s, "")
        for s in claim.sources
    )
    words = _words(own)
    return all(_words(name) & words for name in claim.people if name.strip())


def l1(
    claims: Sequence[Claim],
    source_text: Mapping[str, str],
    *,
    today: date | None = None,
    owner_zone: tzinfo | None = None,
) -> Check:
    """Grounding self-check, in code (owner decision, 2026-11-25).

    * **Hard fail** ``person_not_in_source``: a person the claim names
      doesn't appear in any source it cites. Catches invented people.
    * **Hard fail** ``owner_promise_not_from_owner`` (#66): a commitment by
      the owner may cite only the owner's own messages and records, never
      an email or other untrusted text, quoted or not. A reply can quote
      "the owner wrote: I'll lend you my car"; that quote is the sender's.
    * **Hard fail** ``time_zone_mismatch`` (#66, when ``today`` and
      ``owner_zone`` are given): a source gives a time with its zone, and
      the claim's time or date doesn't match it converted to the owner's
      zone (:func:`jarvis_verify.zones.check`).
    * **Flag** ``low_overlap``: the claim shares no meaningful word with
      its sources. Paraphrase is common, so this doesn't reject; the L2
      verifier is told to check the claim closely.
    """
    problems: list[str] = []
    flags: list[str] = []
    for claim in claims:
        cited = " ".join(source_text.get(s, "") for s in claim.sources)
        words = _words(cited)
        if any(not (_words(name) & words) for name in claim.people if name.strip()):
            problems.append(f"{claim.ref}:person_not_in_source")
        if claim.owner_promise and any(is_untrusted(s) for s in claim.sources):
            problems.append(f"{claim.ref}:owner_promise_not_from_owner")
        elif (
            claim.kind == "commitment"
            and claim.people
            and any(is_untrusted(s) for s in claim.sources)
            and not _people_in_own_words(claim, source_text)
        ):
            # A promise to the owner whose promiser appears only in quoted
            # text: the direction may be mislabelled, so it isn't trusted.
            problems.append(f"{claim.ref}:promise_only_in_quoted_text")
        if (
            today is not None
            and owner_zone is not None
            and not zones.check(
                claim.text,
                claim.due,
                [source_text.get(s, "") for s in claim.sources],
                today,
                owner_zone,
            )
        ):
            problems.append(f"{claim.ref}:time_zone_mismatch")
        if _words(claim.text) and not (_words(claim.text) & words):
            flags.append(f"{claim.ref}:low_overlap")
    return Check(
        Level.L1,
        passed=not problems,
        problems=tuple(problems),
        flags=tuple(flags),
        notes=tuple(_note(p) for p in problems),
    )
