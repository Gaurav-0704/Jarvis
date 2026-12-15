"""The Board (#141; master brief section 7, owner decisions 2026-12-04/05).

An on-demand council for judgment calls on a business task's options.
Three members with fixed roles (:class:`Member`), each a separate model
call with the ``board`` role and the pinned ``board_member`` prompt:

* **round 1**: each member writes an independent view, seeing the same
  input and nothing of the others';
* **round 2**: one rebuttal: each member sees the other two round 1 views
  (code-serialised, as data) and gives its final view.

Input is only code-checked data: the task's scope, the owner's own thread
(``S`` refs) and the department's verified result (findings and option
points as ``I`` refs). Never raw untrusted content, and no tools.

A view is a pick (an option's exact name, or ``none``) and points for or
against options, each citing ``S`` or ``I`` refs; code maps them to source
ids and refuses anything else. **The pick is decided by code**
(:func:`tally`): an option two or more members pick in round 2, else no
pick. Every member whose final pick differs is a dissent. Service code
verifies every point (L0-L2), has the Business CEO review it (L3) and
renders it; this module writes nothing.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from jarvis_agents import prompts
from jarvis_agents import thread as threads
from jarvis_agents.gateway import Effort, Gateway, Message, ModelRequest, Reservation
from jarvis_agents.output import (
    AgentOutputError,
    check_shape,
    clean_name,
    clean_text,
    load_object,
    quote,
    take,
)
from jarvis_agents.roles import Role
from jarvis_agents.strategy_research import (
    MAX_TEXT_CHARS,
    exact_fields,
    nonempty_text,
)

PROMPT = "board_member"
NO_PICK = "none"
MAX_POINTS = 6
MAX_SOURCES = 5
ROUNDS = 2
CALLS = ROUNDS * 3  # the most model calls one board makes


class Member(StrEnum):
    """The three fixed seats. Code picks who sits; a model can't add one."""

    ADVOCATE = "advocate"
    SKEPTIC = "skeptic"
    OWNERS_LENS = "owners_lens"

    @property
    def label(self) -> str:
        """The seat's name as the owner reads it."""
        return LABELS[self]


LABELS: dict[Member, str] = {
    Member.ADVOCATE: "Advocate",
    Member.SKEPTIC: "Skeptic",
    Member.OWNERS_LENS: "Owner's lens",
}


class Stance(StrEnum):
    """Whether a point argues for or against its option."""

    FOR = "for"
    AGAINST = "against"


_POINT_FIELDS = ("option", "stance", "text", "sources")

VIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "pick": {"type": "string"},
        "points": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "option": {"type": "string"},
                    "stance": {"type": "string", "enum": [s.value for s in Stance]},
                    "text": {"type": "string"},
                    "sources": {"type": "array", "items": {"type": "string"}},
                },
                "required": list(_POINT_FIELDS),
                "additionalProperties": False,
            },
        },
    },
    "required": ["pick", "points"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class BoardPoint:
    """One argument. ``option`` is an option's canonical name; ``sources``
    are source ids (owner messages, or the sources of a cited claim)."""

    option: str
    stance: Stance
    text: str
    sources: tuple[str, ...]


@dataclass(frozen=True)
class View:
    """A checked view. ``pick`` is an option's canonical name or None."""

    member: Member
    round: int
    pick: str | None
    points: tuple[BoardPoint, ...]
    request_id: uuid.UUID | None = None
    prompt_ref: str = ""

    def as_data(self) -> dict[str, Any]:
        """The view as data for another member's rebuttal (no source ids)."""
        return {
            "member": self.member.label,
            "pick": self.pick or NO_PICK,
            "points": [
                {"option": p.option, "stance": p.stance.value, "text": p.text}
                for p in self.points
            ],
        }


@dataclass(frozen=True)
class Outcome:
    """The board's result, decided by code from the final views."""

    options: tuple[str, ...]
    views: tuple[View, ...]  # the final (round 2) view of each member
    pick: str | None  # None: no option has two or more picks
    votes: Mapping[str, int]

    def as_data(self, refs: Mapping[str, str] | None = None) -> str:
        """The outcome as JSON, for the CEO's review (code-serialised)."""
        refs = refs or {}
        return json.dumps(
            {
                "options": list(self.options),
                "pick_by_code": self.pick or "no pick: the board is split",
                "views": [
                    {
                        "member": v.member.label,
                        "pick": v.pick or NO_PICK,
                        "points": [
                            {
                                "option": p.option,
                                "stance": p.stance.value,
                                "text": p.text,
                                "sources": [refs.get(s, s) for s in p.sources],
                            }
                            for p in v.points
                        ],
                    }
                    for v in self.views
                ],
            },
            ensure_ascii=False,
            indent=1,
        )

    @property
    def dissents(self) -> tuple[View, ...]:
        """Every member whose final pick isn't the board's pick (all of
        them when there is no pick)."""
        return tuple(v for v in self.views if self.pick is None or v.pick != self.pick)


@dataclass(frozen=True)
class BoardInput:
    """What every member is shown. ``options`` are canonical names;
    ``claims`` maps ``I`` refs to their source ids; ``data`` is the
    code-serialised research (findings and points tagged with ``I`` refs)."""

    scope: str
    thread: Sequence[threads.ThreadMessage]
    options: tuple[str, ...]
    claims: Mapping[str, tuple[str, ...]]
    data: str

    def refs(self) -> dict[str, tuple[str, ...]]:
        """Every ref a point may cite, mapped to source ids."""
        out: dict[str, tuple[str, ...]] = {
            ref: (sid,) for ref, sid in threads.owner_refs(self.thread).items()
        }
        out.update(self.claims)
        return out


def _canonical(name: object, options: Sequence[str], what: str) -> str:
    text = " ".join(clean_text(name, what, 120).split())
    for option in options:
        if text.casefold() == option.casefold():
            return option
    msg = f"{what} isn't one of the options"
    raise AgentOutputError(msg)


def parse_view(text: str, member: Member, round_no: int, board: BoardInput) -> View:
    """Check a member's JSON answer against the options and the refs it was
    shown. Anything else refuses the whole view."""
    data = load_object(text, VIEW_SCHEMA["required"], "board view")
    check_shape(data, VIEW_SCHEMA)
    raw_pick = data["pick"]
    pick = (
        None
        if isinstance(raw_pick, str) and raw_pick.strip().casefold() == NO_PICK
        else _canonical(raw_pick, board.options, "pick")
    )
    known = board.refs()
    points: list[BoardPoint] = []
    for raw in take(data["points"], "points", MAX_POINTS):
        p = exact_fields(raw, _POINT_FIELDS, "board point")
        try:
            stance = Stance(p["stance"])
        except ValueError:
            msg = "unknown stance"
            raise AgentOutputError(msg) from None
        cited = [
            clean_text(s, "source", 80)
            for s in take(p["sources"], "sources", MAX_SOURCES)
        ]
        if not cited:
            msg = "a board point cites no source"
            raise AgentOutputError(msg)
        if not set(cited) <= set(known):
            msg = "a board point cites something it wasn't shown"
            raise AgentOutputError(msg)
        sources = tuple(dict.fromkeys(s for ref in cited for s in known[ref]))
        points.append(
            BoardPoint(
                option=_canonical(p["option"], board.options, "point option"),
                stance=stance,
                text=nonempty_text(p["text"], "point text", MAX_TEXT_CHARS),
                sources=sources,
            )
        )
    if not points:
        msg = "a board view has no points"
        raise AgentOutputError(msg)
    return View(member=member, round=round_no, pick=pick, points=tuple(points))


def tally(options: Sequence[str], final: Sequence[View]) -> Outcome:
    """The board's pick, in code: an option two or more members pick in
    their final view. Exactly one view per member is required."""
    if sorted(v.member for v in final) != sorted(Member):
        msg = "the board needs one final view per member"
        raise ValueError(msg)
    votes = Counter(v.pick for v in final if v.pick is not None)
    top = [o for o, n in votes.items() if n >= 2]
    return Outcome(
        options=tuple(options),
        views=tuple(sorted(final, key=lambda v: list(Member).index(v.member))),
        pick=top[0] if top else None,
        votes=dict(votes),
    )


def _parts(board: BoardInput, round_no: int, others: Sequence[View]) -> list[str]:
    parts = [
        f"Round {round_no} of {ROUNDS}."
        + (
            " Write your independent view."
            if round_no == 1
            else " This is the one rebuttal round: read the other members' "
            "views, answer them, and give your final view."
        ),
        quote("scope", board.scope),
        threads.render(board.thread),
        quote("options", json.dumps(list(board.options), ensure_ascii=False)),
        quote("research", board.data),
    ]
    if others:
        parts.append(
            quote(
                "other_views",
                json.dumps([v.as_data() for v in others], ensure_ascii=False, indent=1),
            )
        )
    return parts


# The costliest character for the byte-counted estimate: 4 bytes in UTF-8.
WORST_CHAR = "\U0001f600"


def worst_view(board: BoardInput, member: Member) -> View:
    """The largest view a member can return: every point at full length, in
    the costliest characters there are (4 bytes in UTF-8, as an emoji is;
    the estimate counts bytes and JSON keeps them as they are, review of
    #322), on the longest option name."""
    longest = max(board.options, key=len)
    return View(
        member=member,
        round=1,
        pick=longest,
        points=tuple(
            BoardPoint(
                option=longest,
                stance=Stance.AGAINST,
                text=WORST_CHAR * MAX_TEXT_CHARS,
                sources=(),
            )
            for _ in range(MAX_POINTS)
        ),
    )


def input_text(board: BoardInput, assistant_name: str) -> str:
    """The largest prompt one board call sends: a round 2 call, rendered by
    the same code as a real one, with the two other views at their worst
    size. Used to size the Board's budget envelope."""
    prompt = prompts.load(PROMPT).render(
        assistant_name=clean_name(assistant_name),
        member=max((m.label for m in Member), key=len),
    )
    others = [worst_view(board, m) for m in (Member.SKEPTIC, Member.OWNERS_LENS)]
    return prompt + "\n\n".join(_parts(board, ROUNDS, others))


async def view[R: Reservation](
    gateway: Gateway[R],
    *,
    owner_id: uuid.UUID,
    assistant_name: str,
    member: Member,
    round_no: int,
    board: BoardInput,
    others: Sequence[View] = (),
    budget: R | None = None,
) -> View:
    """One member's view in one round (one model call). ``budget`` is the
    Board's envelope (:meth:`Gateway.hold_budget`) the call draws from."""
    if round_no not in (1, 2) or (round_no == 1) != (not others):
        msg = "round 1 sees no other views; round 2 sees the others' round 1"
        raise ValueError(msg)
    prompt = prompts.load(PROMPT)
    response = await gateway.complete(
        ModelRequest(
            owner_id=owner_id,
            role=Role.BOARD,
            system=prompt.render(
                assistant_name=clean_name(assistant_name), member=member.label
            ),
            messages=[
                Message(
                    role="user", content="\n\n".join(_parts(board, round_no, others))
                )
            ],
            effort=Effort.MEDIUM,
            response_schema=VIEW_SCHEMA,
            budget=budget,
        )
    )
    if response.stop_reason != "end_turn":
        msg = f"board member stopped early ({response.stop_reason})"
        raise AgentOutputError(msg)
    checked = parse_view(response.text, member, round_no, board)
    return View(
        member=checked.member,
        round=checked.round,
        pick=checked.pick,
        points=checked.points,
        request_id=response.request_id,
        prompt_ref=prompt.ref,
    )


BOARD_PHRASE = "ask the board"
_PUNCTUATION = ".!?,;: \t\n"


def is_board_request(text: str) -> bool:
    """Whether an owner's message is exactly the request for the Board
    ("Ask the board", any case, trailing punctuation allowed). Code decides
    this, never a model: the Board runs only when the owner asks (owner
    decision 2026-12-05)."""
    return " ".join(text.split()).strip(_PUNCTUATION).casefold() == BOARD_PHRASE
