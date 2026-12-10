"""Action kinds the executor can run, and their typed payloads (ADR 0022).

A payload is the exact request the executor will send: typed, bounded,
checked here when the proposal is made and again by the executor. Adding a
kind is a reviewed change (approval code is a protected path).

``owner_alarm`` marks a kind the kill switch does not stop (Phase 8 D8: the
owner's own emergency call); stop-all outbound stops every kind.
"""

from __future__ import annotations

import re
import secrets
import string
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from jarvis_core.google.connection import CALENDAR_APP, GMAIL_COMPOSE
from jarvis_core.google.mail import MESSAGE_ID
from jarvis_guardian.dlp import redact
from jarvis_guardian.egress import web_url

_EMAIL = re.compile(r"[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,63}")
_THREAD = re.compile(r"[0-9a-f]{1,32}")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _one_line(value: str, field: str) -> str:
    if "\n" in value or "\r" in value or _CONTROL.search(value):
        msg = f"{field} must be one line with no control characters"
        raise ValueError(msg)
    return value


class EmailDraft(BaseModel):
    """A Gmail draft. Never sent by the system (rule 3)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    to: str = Field(max_length=320)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=10_000)
    thread_id: str | None = None
    # The original email's Message-ID, so the draft threads in every client.
    in_reply_to: str | None = Field(default=None, max_length=512)

    @field_validator("in_reply_to")
    @classmethod
    def _in_reply_to(cls, value: str | None) -> str | None:
        if value is not None and not MESSAGE_ID.fullmatch(value):
            msg = "in_reply_to must be one Message-ID"
            raise ValueError(msg)
        return value

    @field_validator("to")
    @classmethod
    def _to(cls, value: str) -> str:
        if not _EMAIL.fullmatch(value):
            msg = "to must be one plain email address"
            raise ValueError(msg)
        return value.lower()

    @field_validator("subject")
    @classmethod
    def _subject(cls, value: str) -> str:
        return _one_line(value, "subject")  # no header injection

    @field_validator("body")
    @classmethod
    def _body(cls, value: str) -> str:
        if _CONTROL.search(value):
            msg = "body has control characters"
            raise ValueError(msg)
        return value

    @field_validator("thread_id")
    @classmethod
    def _thread(cls, value: str | None) -> str | None:
        if value is not None and not _THREAD.fullmatch(value):
            msg = "thread_id must be a Gmail thread id"
            raise ValueError(msg)
        return value


class CalendarEventDraft(BaseModel):
    """An event on the assistant's own calendar. No attendees, ever, in
    slice 4 (owner decision 2026-12-05): attendees make Google email people."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1, max_length=200)
    start: datetime
    end: datetime
    time_zone: str = Field(max_length=64)

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        return _one_line(value, "title")

    @field_validator("time_zone")
    @classmethod
    def _zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            msg = "time_zone must be an IANA zone"
            raise ValueError(msg) from None
        return value

    @model_validator(mode="after")
    def _times(self) -> CalendarEventDraft:
        if self.start.tzinfo is None or self.end.tzinfo is None:
            msg = "start and end need a time zone offset"
            raise ValueError(msg)
        if not timedelta(minutes=5) <= self.end - self.start <= timedelta(hours=12):
            msg = "an event lasts 5 minutes to 12 hours"
            raise ValueError(msg)
        return self


MAX_WEB_PAGES = 5


class WebFetch(BaseModel):
    """Web pages to fetch for research (Phase 5 slice 3, ADR 0028): one card,
    one passkey, at most five pages. Each URL is checked by the egress rules
    (https, no query string, no credentials, no reserved host) and stored in
    its canonical form, which is what the owner signs and the executor
    fetches. A URL the DLP filter flags is refused, never redacted. Links
    found inside fetched pages are never proposed (#68)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    urls: tuple[str, ...] = Field(min_length=1, max_length=MAX_WEB_PAGES)

    @field_validator("urls")
    @classmethod
    def _urls(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        out: list[str] = []
        for raw in value:
            url, problem = web_url(raw)
            if url is None:
                msg = f"url refused: {problem}"
                raise ValueError(msg)
            if redact(url).findings:
                msg = "url refused: dlp"
                raise ValueError(msg)
            if url in out:
                msg = "url refused: duplicate"
                raise ValueError(msg)
            out.append(url)
        return tuple(out)

    def hosts(self) -> list[str]:
        """The distinct hosts, in order (the egress set for this run)."""
        return list(dict.fromkeys(u.split("/", 3)[2] for u in self.urls))


# Emergency calls (Phase 8, ADR 0038). The spoken words are fixed here, by
# id: no data, no assistant name, nothing a model wrote.
SPOKEN_TEXT = {
    "security_alert_v1": (
        "This is your personal assistant. There is an urgent security alert. "
        "Please open the app."
    ),
    # The owner's own test call (Phase 8 slice 2, #221).
    "test_call_v1": (
        "This is your personal assistant. This is a test of your emergency "
        "call. No action is needed."
    ),
}
# The Guardian finding kinds that may call (owner decision D2, 2026-12-05).
CALLING_KINDS = ("audit_check_failed", "self_audit_failed", "recovery_used")


class OwnerVerifyCall(BaseModel):
    """Call the owner's new number once to speak a verification code. The
    code is made by the executor when it calls (never in the payload)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    number_id: uuid.UUID


class OwnerTestCall(BaseModel):
    """One test call to the owner's verified number, saying the fixed test
    words (#221). Proposed only by the emergency routes, after a step-up."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    number_id: uuid.UUID


class StandingCallRule(BaseModel):
    """The standing approval's rule (ADR 0038 decision 2): which number,
    which finding kinds, how long to wait, the caps and the fixed words. The
    owner signs it once; the executor re-verifies it before every call."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    number_id: uuid.UUID
    # Exactly a keyed name hash (``h1:<kid>:<64 hex>``, db.sealed): it is
    # exempt from the DLP filter, so nothing else may ride in it.
    number_hash: str = Field(pattern=r"^h1:[A-Za-z0-9_-]{1,32}:[0-9a-f]{64}$")
    triggers: tuple[str, ...] = Field(min_length=1, max_length=len(CALLING_KINDS))
    wait_minutes: int = Field(ge=1, le=24 * 60)
    max_per_day: int = Field(ge=1, le=10)
    min_gap_minutes: int = Field(ge=1, le=24 * 60)
    text_id: str

    @field_validator("triggers")
    @classmethod
    def _triggers(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not set(value) <= set(CALLING_KINDS) or len(set(value)) != len(value):
            msg = "triggers must be distinct calling kinds"
            raise ValueError(msg)
        return tuple(sorted(value))

    @field_validator("text_id")
    @classmethod
    def _text(cls, value: str) -> str:
        if value not in SPOKEN_TEXT:
            msg = "text_id must name a fixed text"
            raise ValueError(msg)
        return value


MAX_PEER_TEXT = 4000
FEDERATION_LEVELS = ("friend", "partner")
MAX_PEER_NAME = 64


def peer_name(value: str | None) -> str | None:
    """A name shown to the other side: device-name rules (ADR 0032)."""
    if value is None:
        return None
    if not value.strip() or len(value) > MAX_PEER_NAME:
        msg = "name must be 1-64 characters"
        raise ValueError(msg)
    if not all(ch.isalnum() or ch in " .'-" for ch in value):
        msg = "name has characters that aren't allowed"
        raise ValueError(msg)
    return value


class FederationPair(BaseModel):
    """Redeem an invite (Phase 10 slice 3, ADR 0034 decision 4): the owner
    approves sending their public keys, a fresh handle and their chosen name
    to the inviter at the invite's host. The invite string is the credential
    for the inviter's pairing route; only HMACs derived from it are sent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    invite: str = Field(min_length=10, max_length=400)
    level: str = "friend"
    name: str | None = None

    @field_validator("invite")
    @classmethod
    def _invite(cls, value: str) -> str:
        # The DLP exemption for this field holds only for a real invite.
        from jarvis_federation.pairing import InviteError, parse_invite

        try:
            return parse_invite(value).to_string()
        except InviteError:
            msg = "not an invite"
            raise ValueError(msg) from None

    @field_validator("level")
    @classmethod
    def _level(cls, value: str) -> str:
        if value not in FEDERATION_LEVELS:
            msg = "level must be friend or partner"
            raise ValueError(msg)
        return value

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        return peer_name(value)


class FederationAccept(BaseModel):
    """Accept a pending pairing after the owner typed the right number: the
    executor sends ``pair_accept`` to the peer and the pairing becomes
    active at ``level``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    peer_id: uuid.UUID
    level: str = "friend"
    name: str | None = None

    @field_validator("level")
    @classmethod
    def _level(cls, value: str) -> str:
        if value not in FEDERATION_LEVELS:
            msg = "level must be friend or partner"
            raise ValueError(msg)
        return value

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        return peer_name(value)


class FederationUnpairNotice(BaseModel):
    """Tell a peer the pairing is over (optional, D10), then unpair."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    peer_id: uuid.UUID


class FederationKeyRotation(BaseModel):
    """Rotate this owner's federation keys (D3, #302): a hand-over signed by
    the old key goes to every active peer, then the new keys replace the
    old."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rotate: bool = Field(default=True)

    @field_validator("rotate")
    @classmethod
    def _rotate(cls, value: bool) -> bool:
        if value is not True:
            msg = "rotate must be true"
            raise ValueError(msg)
        return value


class FederationMessage(BaseModel):
    """A message to a paired assistant (Phase 10 slice 2, ADR 0034): the
    owner's own text, one signed approval per message (rule 1). The executor
    seals it to the peer's key and POSTs it to the peer's inbox; nothing
    else is sent. Outbound DLP runs on the text when proposed and again
    before sending (ADR 0022 D5)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    peer_id: uuid.UUID
    text: str = Field(min_length=1, max_length=MAX_PEER_TEXT)

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        if not value.strip():
            msg = "text must not be blank"
            raise ValueError(msg)
        return value


# Free/busy (Phase 10 slice 4c, D6, D7): blocks are on a 15-minute grid.
FREEBUSY_GRID_MINUTES = 15
FREEBUSY_MAX_DAYS = 28


class FreeBusyQuery(BaseModel):
    """Ask a paired assistant when its owner is busy (Phase 10 slice 4c). It
    carries nothing of this owner's, but it is still a send to someone else:
    one signed approval per query (rule 1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    peer_id: uuid.UUID


class FreeBusyRule(BaseModel):
    """The standing approval to answer one peer's free/busy queries (D7,
    ADR 0038's standing mode): which peer, how many days ahead, the owner's
    hours (minutes from local midnight, on the 15-minute grid) and a daily
    cap. The owner signs it once; the executor re-verifies it before every
    answer. An answer holds busy blocks only, from the Jarvis calendar and
    the hours outside the owner's day (D6): no titles, places, attendees or
    calendar names."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    peer_id: uuid.UUID
    days: int = Field(default=14, ge=1, le=FREEBUSY_MAX_DAYS)
    day_start: int = Field(default=8 * 60, ge=0, le=24 * 60)
    day_end: int = Field(default=20 * 60, ge=0, le=24 * 60)
    # At most the per-recipient daily outbound limit (#70), so the rule
    # never promises more than the executor would send.
    max_per_day: int = Field(default=5, ge=1, le=10)

    @model_validator(mode="after")
    def _hours(self) -> FreeBusyRule:
        grid = FREEBUSY_GRID_MINUTES
        if self.day_start % grid or self.day_end % grid:
            msg = "the hours must be on the 15-minute grid"
            raise ValueError(msg)
        if self.day_start >= self.day_end:
            msg = "the day must start before it ends"
            raise ValueError(msg)
        return self


# Meetings (Phase 10 slice 4d, D8): a hold on each owner's own Jarvis
# calendar, made by each side's executor. Never attendees, never a Google
# invitation: nobody's Google emails anyone.
MEETING_MIN = timedelta(minutes=15)
MEETING_MAX = timedelta(hours=8)


class _Hold(BaseModel):
    """The hold an owner signs for: a title made by code, the times on the
    15-minute grid, and the owner's own time zone."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: str = Field(min_length=1, max_length=200)
    start: datetime
    end: datetime
    time_zone: str = Field(max_length=64)

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        return _one_line(value, "title")

    @field_validator("time_zone")
    @classmethod
    def _zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            msg = "time_zone must be an IANA zone"
            raise ValueError(msg) from None
        return value

    @model_validator(mode="after")
    def _times(self) -> _Hold:
        if self.start.tzinfo is None or self.end.tzinfo is None:
            msg = "start and end need a time zone offset"
            raise ValueError(msg)
        grid = FREEBUSY_GRID_MINUTES * 60
        if int(self.start.timestamp()) % grid or int(self.end.timestamp()) % grid:
            msg = "a meeting is on the 15-minute grid"
            raise ValueError(msg)
        if not MEETING_MIN <= self.end - self.start <= MEETING_MAX:
            msg = "a meeting lasts 15 minutes to 8 hours"
            raise ValueError(msg)
        return self

    def hold(self) -> CalendarEventDraft:
        """The event the executor writes: no attendees (D8)."""
        return CalendarEventDraft(
            title=self.title, start=self.start, end=self.end, time_zone=self.time_zone
        )


class MeetingRequest(_Hold):
    """Ask a paired assistant's owner to meet (slice 4d). One signed approval
    covers sending the request (the times only) and, if the peer's owner
    accepts in time, the hold on this owner's own Jarvis calendar."""

    peer_id: uuid.UUID


class MeetingAccept(_Hold):
    """Accept a peer's meeting request: the hold on this owner's own Jarvis
    calendar, then the reply. Nothing is added without this signature."""

    meeting_id: uuid.UUID
    peer_id: uuid.UUID


class MeetingDecline(BaseModel):
    """Decline a peer's meeting request: the reply only."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    meeting_id: uuid.UUID
    peer_id: uuid.UUID


# Shared lists with a Partner peer (Phase 10 slice 4e, D5). Ids are made by
# code: 24 lower-case letters (about 113 bits), so the DLP filter, which
# redacts digit runs, never touches them. Names and lines are one line.
LIST_NAME_MAX = 60
LIST_TEXT_MAX = 200
LIST_OPS_MAX = 20
_LIST_ID = re.compile(r"[a-z]{24}")
_LINE_BREAKS = re.compile("[\u0085\u2028\u2029]")


def new_list_id() -> str:
    """A new list or line id."""
    return "".join(secrets.choice(string.ascii_lowercase) for _ in range(24))


def _list_id(value: str) -> str:
    if not _LIST_ID.fullmatch(value):
        msg = "id must be 24 lower-case letters"
        raise ValueError(msg)
    return value


ListId = Annotated[str, AfterValidator(_list_id)]


def list_text(value: str, field: str) -> str:
    """A list name or line: one line, not blank (slice 4e). Unicode line
    and paragraph separators count as a second line; tabs become spaces
    (review of #548)."""
    value = value.replace("\t", " ")
    _one_line(value, field)
    if _LINE_BREAKS.search(value):
        msg = f"{field} must be one line"
        raise ValueError(msg)
    if not value.strip():
        msg = f"{field} must not be blank"
        raise ValueError(msg)
    return value


class ListAdd(BaseModel):
    """Add a line."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    op: Literal["add"]
    item: ListId
    text: str = Field(min_length=1, max_length=LIST_TEXT_MAX)

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        return list_text(value, "text")


class ListDone(BaseModel):
    """Tick a line, or untick it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    op: Literal["done"]
    item: ListId
    done: bool


class ListRemove(BaseModel):
    """Remove a line."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    op: Literal["remove"]
    item: ListId


ListOp = Annotated[ListAdd | ListDone | ListRemove, Field(discriminator="op")]


class ListChange(BaseModel):
    """A change to a list shared with a Partner peer (slice 4e, D5): sent to
    the peer, then applied to this owner's own copy. One signed approval per
    change (rule 1); outbound DLP runs on the text when proposed and again
    before sending. The peer's owner applies it only by their own approval."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    peer_id: uuid.UUID
    list_id: ListId
    name: str = Field(min_length=1, max_length=LIST_NAME_MAX)
    ops: tuple[ListOp, ...] = Field(min_length=1, max_length=LIST_OPS_MAX)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return list_text(value, "name")

    @model_validator(mode="after")
    def _one_op_per_item(self) -> ListChange:
        items = [op.item for op in self.ops]
        if len(set(items)) != len(items):
            msg = "one change per line at a time"
            raise ValueError(msg)
        return self

    def wire(self) -> dict[str, Any]:
        """The envelope payload: the list, its name and the changes only."""
        return {
            "list": self.list_id,
            "name": self.name,
            "ops": [op.model_dump(mode="json") for op in self.ops],
        }


class ListApply(ListChange):
    """Apply a change a Partner peer sent to this owner's own copy of the
    list: a local write, nothing is sent. It carries the change as shown to
    the owner; the executor checks it is the one that arrived."""

    change_id: uuid.UUID


# GitHub issues filed from Engineering items (Phase 7 slice 2, ADR 0040).
ISSUE_LABELS = ("fix", "feature", "owner-only-review", "from-assistant")
_REPO = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
# @-mentions and cross-repository references notify people or backlink
# other repositories once an issue is filed (review of #305): refused.
_MENTION = re.compile(r"(?<![\w.])@[a-z0-9][\w-]*|\b[\w.-]+/[\w.-]+#\d+", re.IGNORECASE)


class GitHubIssue(BaseModel):
    """An issue in the instance's engineering repository. Built by code from
    an Engineering item: the repository comes from config (never a model),
    the labels from a fixed set, and the ready-to-run prompt is never filed.
    The executor refuses it if the configured repository has changed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    repo: str
    # The Engineering item this files, set by code: the writer's marker, so a
    # card proposed again after a lost answer adopts the issue (review of #305).
    item_id: uuid.UUID
    title: str = Field(min_length=1, max_length=256)
    body: str = Field(min_length=1, max_length=20_000)
    labels: tuple[str, ...] = Field(min_length=2, max_length=3)

    @field_validator("repo")
    @classmethod
    def _repo(cls, value: str) -> str:
        if not _REPO.fullmatch(value) or ".." in value:
            msg = "repo must be owner/name"
            raise ValueError(msg)
        return value

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        if _MENTION.search(value):
            msg = "title has a mention or a cross-repository reference"
            raise ValueError(msg)
        return _one_line(value, "title")

    @field_validator("body")
    @classmethod
    def _body(cls, value: str) -> str:
        if _CONTROL.search(value):
            msg = "body has control characters"
            raise ValueError(msg)
        if _MENTION.search(value):
            msg = "body has a mention or a cross-repository reference"
            raise ValueError(msg)
        return value

    @field_validator("labels")
    @classmethod
    def _labels(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        kinds = [label for label in value if label in ("fix", "feature")]
        if (
            not set(value) <= set(ISSUE_LABELS)
            or len(set(value)) != len(value)
            or "from-assistant" not in value
            or len(kinds) != 1
        ):
            msg = "labels: fix or feature, from-assistant, maybe owner-only-review"
            raise ValueError(msg)
        return tuple(sorted(value))


@dataclass(frozen=True)
class ActionKind:
    """What the executor needs to know about one kind of action."""

    name: str
    payload: type[BaseModel]
    scope: str | None  # the Google scope it needs (None: no Google call)
    owner_alarm: bool = False
    risk: str = "medium"

    def recipients(self, payload: BaseModel) -> list[str]:
        """Who the action reaches, for per-recipient rate limits."""
        if isinstance(payload, EmailDraft):
            return [payload.to]
        if isinstance(payload, GitHubIssue):
            return [f"repo:{payload.repo}"]  # owner decision D2: 3/hour, 10/day
        if isinstance(payload, WebFetch):
            return payload.hosts()  # per-host limits: no hammering one site
        if isinstance(payload, OwnerTestCall):
            # Its own key: test calls never use up the alarm's per-number
            # limits (#70), which the alarm checks on "number:<id>".
            return [f"test-number:{payload.number_id}"]
        if isinstance(payload, (FederationMessage, FederationAccept)):
            return [f"peer:{payload.peer_id}"]
        if isinstance(payload, (FederationUnpairNotice, FreeBusyQuery)):
            return [f"peer:{payload.peer_id}"]
        if isinstance(payload, (MeetingRequest, MeetingAccept, MeetingDecline)):
            return [f"peer:{payload.peer_id}"]
        if isinstance(payload, ListApply):
            # Nothing is sent: its own key, so applying never uses up the
            # owner's sends to that peer.
            return [f"lists:{payload.peer_id}"]
        if isinstance(payload, ListChange):
            return [f"peer:{payload.peer_id}"]
        if isinstance(payload, FreeBusyRule):
            # Its own key: answers never use up the owner's messages to
            # that peer (#70 per-recipient limits).
            return [f"freebusy:{payload.peer_id}"]
        if isinstance(payload, FederationPair):
            return ["federation:pairing"]
        if isinstance(payload, FederationKeyRotation):
            return ["federation:rotation"]
        if isinstance(payload, (OwnerVerifyCall, StandingCallRule)):
            return [f"number:{payload.number_id}"]
        return []


KINDS: dict[str, ActionKind] = {
    "email.draft.create": ActionKind("email.draft.create", EmailDraft, GMAIL_COMPOSE),
    "calendar.event.create": ActionKind(
        "calendar.event.create", CalendarEventDraft, CALENDAR_APP, risk="low"
    ),
    "web.fetch": ActionKind("web.fetch", WebFetch, None, risk="medium"),
    # Phase 7 slice 2 (ADR 0040): an issue in the configured repository.
    "github.issue.create": ActionKind(
        "github.issue.create", GitHubIssue, None, risk="medium"
    ),
    # Phase 8 (ADR 0038): calls to the owner's own verified number only.
    "call.owner_verify": ActionKind(
        "call.owner_verify", OwnerVerifyCall, None, risk="low"
    ),
    "call.owner_test": ActionKind("call.owner_test", OwnerTestCall, None, risk="low"),
    # Phase 10 (ADR 0034): a message to a paired assistant.
    "federation.message": ActionKind(
        "federation.message", FederationMessage, None, risk="medium"
    ),
    "federation.pair": ActionKind("federation.pair", FederationPair, None, risk="high"),
    "federation.accept": ActionKind(
        "federation.accept", FederationAccept, None, risk="high"
    ),
    "federation.unpair_notice": ActionKind(
        "federation.unpair_notice", FederationUnpairNotice, None, risk="low"
    ),
    "federation.key_rotation": ActionKind(
        "federation.key_rotation", FederationKeyRotation, None, risk="high"
    ),
    # Standing approval only: the kill switch doesn't stop it (D8); stop-all
    # outbound does.
    "call.owner_emergency": ActionKind(
        "call.owner_emergency", StandingCallRule, None, owner_alarm=True, risk="high"
    ),
    # Phase 10 slice 4c: ask a peer for free/busy (once), and answer one
    # peer's queries (standing only; the kill switch stops it).
    "federation.freebusy_query": ActionKind(
        "federation.freebusy_query", FreeBusyQuery, None, risk="low"
    ),
    "federation.freebusy_answer": ActionKind(
        "federation.freebusy_answer", FreeBusyRule, None, risk="medium"
    ),
    # Phase 10 slice 4d (D8): a meeting request, and the answer to one. The
    # request and the accept each cover a hold on the signer's own Jarvis
    # calendar, so they need its scope; a decline is a reply only.
    "federation.meeting_request": ActionKind(
        "federation.meeting_request", MeetingRequest, CALENDAR_APP, risk="medium"
    ),
    "federation.meeting_accept": ActionKind(
        "federation.meeting_accept", MeetingAccept, CALENDAR_APP, risk="medium"
    ),
    "federation.meeting_decline": ActionKind(
        "federation.meeting_decline", MeetingDecline, None, risk="low"
    ),
    # Slice 4e (D5): a change sent to a Partner peer, and applying one the
    # peer sent (a local write).
    "federation.list_change": ActionKind(
        "federation.list_change", ListChange, None, risk="medium"
    ),
    "federation.list_apply": ActionKind(
        "federation.list_apply", ListApply, None, risk="low"
    ),
}
STANDING_KINDS = frozenset({"call.owner_emergency", "federation.freebusy_answer"})


def parse_payload(action: str, data: dict[str, Any]) -> BaseModel:
    """The typed payload for ``action``; ``ValueError`` if unknown or invalid."""
    kind = KINDS.get(action)
    if kind is None:
        msg = "unknown action kind"
        raise ValueError(msg)
    return kind.payload.model_validate(data)
