"""Free/busy between paired assistants (Phase 10 slice 4c, D6, D7).

**Answering** (the owner's side being asked): a peer's ``freebusy_query``
is queued by the inbox; the executor answers it only under the owner's
**standing** approval for that peer (``federation.freebusy_answer``, a signed
:class:`~jarvis_core.actions.FreeBusyRule`), within the rule's daily cap and
the outbound limits, re-verifying the signature every time. The answer is
busy blocks only, rounded out to 15 minutes, for the rule's window: the
Jarvis calendar's events (all but cancelled ones) plus the hours outside the owner's day
(D6, no new Google scope). No titles, places, attendees or calendar names.

**Asking**: ``federation.freebusy_query`` is one signed approval per query
(rule 1). The answer is accepted only for a query this owner sent that
peer in the last day, once, and only in the strict shape below; it is
stored sealed and shown with its source (``peer_message:<id>``, rule 6).

Routes (session required):

* ``GET /federation/peers/{id}/freebusy``: this owner's standing approval
  for the peer, today's answer counts, and the latest answer received.
* ``POST /federation/peers/{id}/freebusy/standing``: propose the standing
  approval (replacing any open one for that peer). Signed in Approvals.
* ``DELETE /federation/peers/{id}/freebusy/standing``: withdraw it now. No
  passkey: stopping must be easy.
* ``POST /federation/peers/{id}/freebusy/query``: propose one query.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jarvis_core import approvals
from jarvis_core.actions import (
    FREEBUSY_GRID_MINUTES,
    FREEBUSY_MAX_DAYS,
    FreeBusyRule,
)
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.db.models import (
    Approval,
    CalendarEvent,
    FederationPeer,
    FreeBusyAnswer,
    PeerMessage,
)
from jarvis_core.federation_pairing import ApprovalOut, own_peer

router = APIRouter(dependencies=[Depends(require_principal)])

ANSWER = "federation.freebusy_answer"
QUERY = "federation.freebusy_query"
GRID = FREEBUSY_GRID_MINUTES * 60  # seconds
DAY_SECONDS = 24 * 60 * 60
# More blocks than any honest calendar needs in 28 days; the envelope's
# payload cap (32 KiB) holds this many with room to spare.
MAX_BLOCKS = 400
# Events read for one answer: more than MAX_BLOCKS can ever need.
MAX_EVENTS = 2000
# An answer must arrive within this long of the query it answers.
ANSWER_WITHIN = timedelta(days=1)
# A signed rule answers for a year from signing. The card itself expires
# like any proposal (7 days). The expiry the owner signed plus a year is a
# hard limit, so editing ``decided_at`` can't extend it (coordinator review).
RULE_LASTS = timedelta(days=365)
# Everything but a cancelled event is busy: a proposed (tentative) one too,
# so nothing is shown freer than it is (coordinator review).
NOT_BUSY = "cancelled"


def rule_ends(row: Approval) -> datetime | None:
    """When a signed standing rule stops answering: a year from signing,
    never later than a year after the signed card expiry. ``None`` if it
    was never signed."""
    if row.decided_at is None or row.expires_at is None:
        return None
    return min(row.decided_at, row.expires_at) + RULE_LASTS


def rule_live(row: Approval, at: datetime) -> bool:
    """A pending card that can still be signed, or a signed rule still in
    its year."""
    if row.status == "pending":
        return row.expires_at is None or row.expires_at > at
    ends = rule_ends(row)
    return row.status == "approved" and ends is not None and ends > at


def _floor(t: int) -> int:
    return t - t % GRID


def _ceil(t: int) -> int:
    return -(-t // GRID) * GRID


def _merge(spans: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sorted spans with overlapping or touching ones joined."""
    out: list[tuple[int, int]] = []
    for s, e in sorted(spans):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _local(d: date, minutes: int, zone: ZoneInfo) -> int:
    """Unix seconds of ``minutes`` past local midnight on ``d`` (wall clock,
    so 08:00 stays 08:00 across a daylight-saving change)."""
    midnight = datetime(d.year, d.month, d.day, tzinfo=zone)
    return int((midnight + timedelta(minutes=minutes)).timestamp())


def window(now: datetime, rule: FreeBusyRule) -> tuple[int, int]:
    """The answer's window: from ``now`` (down to the grid) for the rule's
    days."""
    start = _floor(int(now.timestamp()))
    return start, start + rule.days * DAY_SECONDS


def busy_blocks(
    events: Iterable[tuple[datetime, datetime]],
    *,
    start: int,
    end: int,
    zone: ZoneInfo,
    day_start: int,
    day_end: int,
) -> list[tuple[int, int]]:
    """Busy blocks in ``[start, end)``: every event, plus the time outside
    the owner's day (``day_start`` to ``day_end`` minutes, local), each
    rounded *out* to the 15-minute grid (so nothing is shown freer than it
    is), then joined. Only times leave this function."""
    spans: list[tuple[int, int]] = []
    first = datetime.fromtimestamp(start, zone).date() - timedelta(days=1)
    last = datetime.fromtimestamp(end, zone).date() + timedelta(days=1)
    closed_from = start
    d = first
    while d <= last:
        opens, closes = _local(d, day_start, zone), _local(d, day_end, zone)
        if opens > closed_from:
            spans.append((_floor(closed_from), _ceil(opens)))
        closed_from = max(closed_from, closes)
        d += timedelta(days=1)
    if closed_from < end:
        spans.append((_floor(closed_from), end))
    for starts_at, ends_at in events:
        s, e = int(starts_at.timestamp()), int(ends_at.timestamp())
        if e <= start or s >= end:
            continue
        spans.append((_floor(max(s, start)), _ceil(min(e, end))))
    return [
        (max(s, start), min(e, end))
        for s, e in _merge(spans)
        if min(e, end) > max(s, start)
    ]


def owner_events(
    db: Session, owner_id: uuid.UUID, start: int, end: int
) -> list[tuple[datetime, datetime]]:
    """The owner's Jarvis-calendar events (any but cancelled) overlapping the window:
    start and end times only (no title or place is even loaded). At most
    ``MAX_EVENTS + 1`` rows: more than ``MAX_EVENTS`` means the caller must
    refuse, never show the rest as free (review of slice 4c)."""
    rows = db.execute(
        select(CalendarEvent.starts_at, CalendarEvent.ends_at)
        .where(
            CalendarEvent.owner_id == owner_id,
            CalendarEvent.status != NOT_BUSY,
            CalendarEvent.starts_at < datetime.fromtimestamp(end, UTC),
            CalendarEvent.ends_at > datetime.fromtimestamp(start, UTC),
        )
        .order_by(CalendarEvent.starts_at)
        .limit(MAX_EVENTS + 1)  # one more, so the caller sees "too many"
    ).all()
    return [(s, e) for s, e in rows]


def answer_payload(
    blocks: list[tuple[int, int]], start: int, end: int
) -> dict[str, Any]:
    """The ``freebusy_answer`` payload: exactly these three keys."""
    return {"from": start, "to": end, "busy": [[s, e] for s, e in blocks]}


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError
    return value


def parse_query(payload: object) -> None:
    """A received query, or ``ValueError``: exactly empty. A query can't
    ask for more (titles, places, a longer window): what is shared is the
    owner's signed rule, never the asker's wish."""
    if payload != {}:
        raise ValueError


def parse_answer(payload: object, now: datetime) -> dict[str, Any]:
    """A received answer in the strict shape, or ``ValueError``: exactly
    ``from``, ``to`` and ``busy``; whole seconds on the 15-minute grid; a
    window of at most 28 days starting near now; at most 400 blocks, in
    order, inside the window. Nothing else (no text) can ride along."""
    if not isinstance(payload, dict) or set(payload) != {"from", "to", "busy"}:
        raise ValueError
    start, end = _int(payload["from"]), _int(payload["to"])
    if (
        start % GRID
        or end % GRID
        or not 0 < end - start <= FREEBUSY_MAX_DAYS * DAY_SECONDS
    ):
        raise ValueError
    if abs(start - now.timestamp()) > DAY_SECONDS:
        raise ValueError
    busy = payload["busy"]
    if not isinstance(busy, list) or len(busy) > MAX_BLOCKS:
        raise ValueError
    blocks: list[list[int]] = []
    previous = start
    for block in busy:
        if not isinstance(block, list) or len(block) != 2:
            raise ValueError
        s, e = _int(block[0]), _int(block[1])
        if s % GRID or e % GRID or not previous <= s < e <= end:
            raise ValueError
        blocks.append([s, e])
        previous = e
    return {"from": start, "to": end, "busy": blocks}


# --- the owner's routes ---------------------------------------------------------


class RuleIn(BaseModel):
    """The owner's choices for one peer's standing approval (defaults: the
    next 14 days, 08:00-20:00 local, at most 5 answers a day)."""

    model_config = ConfigDict(extra="forbid")

    days: int = Field(default=14, ge=1, le=FREEBUSY_MAX_DAYS)
    day_start: int = Field(default=8 * 60, ge=0, le=24 * 60)
    day_end: int = Field(default=20 * 60, ge=0, le=24 * 60)
    max_per_day: int = Field(default=5, ge=1, le=10)


class StandingOut(BaseModel):
    approval_id: uuid.UUID
    status: str  # pending (waiting for the passkey) or approved
    days: int
    day_start: int
    day_end: int
    max_per_day: int


class LatestOut(BaseModel):
    """The newest answer from the peer. ``ref`` is its source (rule 6)."""

    id: uuid.UUID
    ref: str
    received_at: datetime
    start: datetime
    end: datetime
    busy: list[tuple[datetime, datetime]]


class FreeBusyOut(BaseModel):
    standing: StandingOut | None
    answered_today: int
    refused_today: int
    latest: LatestOut | None


def standing_for(
    db: Session, owner_id: uuid.UUID, peer_id: uuid.UUID
) -> tuple[Approval, FreeBusyRule] | None:
    """The owner's newest live standing approval for ``peer_id`` (a card
    that can still be signed, or a signed rule in its year), with its rule.
    An expired one is not shown as shared."""
    at = datetime.now(UTC)
    rows = db.scalars(
        select(Approval)
        .where(
            Approval.owner_id == owner_id,
            Approval.action == ANSWER,
            Approval.mode == "standing",
            Approval.status.in_(("pending", "approved")),
        )
        .order_by(Approval.created_at.desc())
    ).all()
    for row in rows:
        if rule_live(row, at) and approvals.names_peer(row, peer_id):
            try:
                return row, FreeBusyRule.model_validate(json.loads(row.payload or ""))
            except ValueError:
                continue
    return None


def _active_peer(
    db: Session, owner_id: uuid.UUID, peer_id: uuid.UUID
) -> FederationPeer:
    peer = db.scalar(
        select(FederationPeer).where(
            FederationPeer.id == peer_id, FederationPeer.owner_id == owner_id
        )
    )
    if peer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    if peer.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "not_active")
    return peer


def _count(db: Session, owner_id: uuid.UUID, peer_id: uuid.UUID, *statuses: str) -> int:
    """Answers in the last day, counted as the executor's cap counts them
    (by when they were cleared to send)."""
    since = datetime.now(UTC) - timedelta(days=1)
    return int(
        db.scalar(
            select(func.count())
            .select_from(FreeBusyAnswer)
            .where(
                FreeBusyAnswer.owner_id == owner_id,
                FreeBusyAnswer.peer_id == peer_id,
                FreeBusyAnswer.status.in_(statuses),
                FreeBusyAnswer.started_at > since,
            )
        )
        or 0
    )


def _refused_today(db: Session, owner_id: uuid.UUID, peer_id: uuid.UUID) -> int:
    since = datetime.now(UTC) - timedelta(days=1)
    return int(
        db.scalar(
            select(func.count())
            .select_from(FreeBusyAnswer)
            .where(
                FreeBusyAnswer.owner_id == owner_id,
                FreeBusyAnswer.peer_id == peer_id,
                FreeBusyAnswer.status == "refused",
                FreeBusyAnswer.created_at > since,
            )
        )
        or 0
    )


def _at(t: int) -> datetime:
    return datetime.fromtimestamp(t, UTC)


@router.get("/federation/peers/{peer_id}/freebusy", response_model=FreeBusyOut)
def freebusy_route(
    peer_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> FreeBusyOut:
    """What this owner shares with the peer, how often it was used in the
    last day, and the peer's latest answer."""
    owner = principal.user_id
    _active_peer(db, owner, peer_id)
    found = standing_for(db, owner, peer_id)
    standing = None
    if found is not None:
        row, rule = found
        standing = StandingOut(
            approval_id=row.id,
            status=row.status,
            days=rule.days,
            day_start=rule.day_start,
            day_end=rule.day_end,
            max_per_day=rule.max_per_day,
        )
    message = db.scalar(
        select(PeerMessage)
        .where(
            PeerMessage.owner_id == owner,
            PeerMessage.peer_id == peer_id,
            PeerMessage.kind == "freebusy_answer",
        )
        .order_by(PeerMessage.received_at.desc(), PeerMessage.id.desc())
        .limit(1)
    )
    latest = None
    if message is not None:
        body = json.loads(message.body)
        latest = LatestOut(
            id=message.id,
            ref=f"peer_message:{message.id}",
            received_at=message.received_at,
            start=_at(body["from"]),
            end=_at(body["to"]),
            busy=[(_at(s), _at(e)) for s, e in body["busy"]],
        )
    return FreeBusyOut(
        standing=standing,
        # What the cap counts: sent, in flight, or failed after the peer may
        # have received it.
        answered_today=_count(db, owner, peer_id, "sending", "sent", "failed"),
        refused_today=_refused_today(db, owner, peer_id),
        latest=latest,
    )


def _federation_on(settings: Any) -> None:
    if settings.federation_origin is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "federation_off")


@router.post(
    "/federation/peers/{peer_id}/freebusy/standing", response_model=ApprovalOut
)
def standing_route(
    peer_id: uuid.UUID,
    body: RuleIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ApprovalOut:
    """Propose the standing approval for this peer. Any open one for the
    same peer is withdrawn first, so at most one rule per peer is live."""
    _federation_on(settings)
    peer = own_peer(db, principal.user_id, peer_id)  # locked: one at a time
    if peer.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "not_active")
    try:
        rule = FreeBusyRule(peer_id=peer.id, **body.model_dump())
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "bad_rule") from None
    now = datetime.now(UTC)
    approvals.withdraw_open(
        db, principal.user_id, principal.actor, ANSWER, now, peer_id=peer.id
    )
    try:
        row = approvals.propose(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action=ANSWER,
            payload=rule.model_dump(mode="json"),
            summary=(
                "Let the assistant answer a paired assistant's free/busy "
                "questions: busy times only."
            ),
            target=f"federation_peer:{peer.id}",
            source_ref=None,
            now=now,
            mode="standing",
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return ApprovalOut(approval_id=row.id)


@router.delete(
    "/federation/peers/{peer_id}/freebusy/standing",
    status_code=status.HTTP_204_NO_CONTENT,
)
def withdraw_route(
    peer_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> Response:
    """Stop answering this peer now. A session is enough."""
    own_peer(db, principal.user_id, peer_id)
    approvals.withdraw_open(
        db,
        principal.user_id,
        principal.actor,
        ANSWER,
        datetime.now(UTC),
        peer_id=peer_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/federation/peers/{peer_id}/freebusy/query", response_model=ApprovalOut)
def query_route(
    peer_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ApprovalOut:
    """Ask the peer when its owner is busy: one proposal, sent only after
    the owner approves it with a passkey."""
    _federation_on(settings)
    peer = _active_peer(db, principal.user_id, peer_id)
    try:
        row = approvals.propose(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action=QUERY,
            payload={"peer_id": str(peer.id)},
            summary="Ask a paired assistant when its owner is busy",
            target=f"federation_peer:{peer.id}",
            source_ref=None,
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return ApprovalOut(approval_id=row.id)
