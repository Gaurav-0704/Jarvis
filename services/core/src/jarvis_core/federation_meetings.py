"""Meeting requests between paired assistants (Phase 10 slice 4d, D8).

A meeting agreed with a peer becomes a **hold on each owner's own Jarvis
calendar**, made by each side's own executor, with no attendees and
``sendUpdates=none``. Nobody's Google sends anything to anyone.

**Asking** (this owner, "A"): the owner picks a time that is free in the
peer's latest busy times (slice 4c) and signs one approval
(``federation.meeting_request``). It covers sending the request, which holds
the times only, and, if the peer's owner accepts in time, the hold on A's
calendar. The reply is accepted only for that request, from that peer,
once, within :data:`REPLY_WITHIN` (plus a day's slack) of sending and
before the meeting starts. The hold is then made by the executor, which
re-verifies A's signature first.

**Answering** (the peer's owner, "B"): the request is stored and shown; it
never adds anything by itself. B accepts with a passkey
(``federation.meeting_accept``: the hold on B's calendar, then the reply) or
declines (``federation.meeting_decline``: the reply only), within
:data:`REPLY_WITHIN` of receiving it and before it starts.

Each hold's title is fixed by code (:data:`HOLD_TITLE`): nothing the peer
chose, not even its name, goes on a calendar. A request can be cancelled
until it is sent (session only); after that it can only be answered.

Routes (session required):

* ``GET /federation/peers/{id}/meetings``: the latest requests either way.
* ``POST /federation/peers/{id}/meetings``: propose a request.
* ``POST /federation/meetings/{id}/accept`` and ``.../decline``: propose the
  answer to a received request.
* ``POST /federation/meetings/{id}/cancel``: cancel a request not yet sent.
"""

from __future__ import annotations

import contextlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from jarvis_core import approvals, audit
from jarvis_core.actions import (
    FREEBUSY_GRID_MINUTES,
    FREEBUSY_MAX_DAYS,
    MEETING_MAX,
    MEETING_MIN,
    MeetingAccept,
    MeetingDecline,
    MeetingRequest,
)
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.db.models import (
    Approval,
    FederationMeeting,
    FederationPeer,
    PeerMessage,
)
from jarvis_core.federation_pairing import ApprovalOut, own_peer
from jarvis_core.owner_time import owner_zone

router = APIRouter(dependencies=[Depends(require_principal)])

REQUEST = "federation.meeting_request"
ACCEPT = "federation.meeting_accept"
DECLINE = "federation.meeting_decline"
KINDS = (REQUEST, ACCEPT, DECLINE)
GRID = FREEBUSY_GRID_MINUTES * 60  # seconds
# How long the peer's owner has to answer a request, from when it arrived.
REPLY_WITHIN = timedelta(days=7)
# The asker's side allows this much more, for the queue and clocks.
REPLY_SLACK = timedelta(days=1)
# How far ahead a meeting may be asked for.
MAX_AHEAD = timedelta(days=FREEBUSY_MAX_DAYS)
# A time is proposed only from busy times received this recently.
FREE_WITHIN = timedelta(days=1)
SHOWN = 20
# A peer's open requests to this owner, at most (review of #540).
MAX_OPEN = 20


def _seconds(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        msg = "times are whole seconds"
        raise ValueError(msg)
    return value


def check_times(start: int, end: int, now: datetime) -> None:
    """A meeting's times: on the 15-minute grid, 15 minutes to 8 hours long,
    starting after ``now`` and within :data:`MAX_AHEAD`. ``ValueError``
    otherwise."""
    if start % GRID or end % GRID:
        msg = "off the grid"
        raise ValueError(msg)
    if not MEETING_MIN.total_seconds() <= end - start <= MEETING_MAX.total_seconds():
        msg = "too short or too long"
        raise ValueError(msg)
    at = now.timestamp()
    if start <= at or start > at + MAX_AHEAD.total_seconds():
        msg = "not within the window"
        raise ValueError(msg)


def parse_request(payload: dict[str, Any], now: datetime) -> tuple[int, int]:
    """A ``meeting_request`` payload: exactly ``{"start", "end"}`` as epoch
    seconds (:func:`check_times`). No title, place, attendees or text."""
    if set(payload) != {"start", "end"}:
        msg = "a request holds the times only"
        raise ValueError(msg)
    start, end = _seconds(payload["start"]), _seconds(payload["end"])
    check_times(start, end, now)
    return start, end


def request_payload(start: datetime, end: datetime) -> dict[str, int]:
    """What a request sends: the times only."""
    return {"start": int(start.timestamp()), "end": int(end.timestamp())}


def parse_reply(payload: dict[str, Any]) -> bool:
    """A ``meeting_reply`` payload: exactly ``{"accepted": <bool>}``."""
    accepted = payload.get("accepted")
    if set(payload) != {"accepted"} or not isinstance(accepted, bool):
        msg = "a reply is yes or no only"
        raise ValueError(msg)
    return accepted


# The hold's title, fixed by code. Not the peer's name: that is the peer's
# own choice, untrusted (rule 7), and a calendar is read as the owner's own
# data (review of slice 4d). The Assistants screen says who it is with.
HOLD_TITLE = "Meeting with a paired assistant"


def is_free(body: dict[str, Any], start: int, end: int) -> bool:
    """Whether ``[start, end)`` lies inside a free/busy answer's window and
    touches none of its busy blocks."""
    if not body["from"] <= start < end <= body["to"]:
        return False
    return all(not (s < end and e > start) for s, e in body["busy"])


class MeetingIn(BaseModel):
    start: datetime
    end: datetime


class MeetingProposed(BaseModel):
    approval_id: uuid.UUID
    meeting_id: uuid.UUID


class MeetingOut(BaseModel):
    id: uuid.UUID
    role: str
    status: str
    reason: str | None
    start: datetime
    end: datetime
    created_at: datetime
    replied_at: datetime | None
    # Sent: the owner's request approval. Received: the request as it came.
    ref: str
    # Sent only: the request approval's state ("pending", "approved", ...)
    # and whether it has gone to the peer.
    approval_status: str | None
    sent: bool
    # Received only: whether the owner can still answer it.
    can_answer: bool


class MeetingsOut(BaseModel):
    meetings: list[MeetingOut]


def _federation_on(settings: Any) -> None:
    if settings.federation_origin is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "federation_off")


def _active(db: Session, owner_id: uuid.UUID, peer_id: uuid.UUID) -> FederationPeer:
    peer = own_peer(db, owner_id, peer_id)
    if peer.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "not_active")
    return peer


def answerable(meeting: FederationMeeting, now: datetime) -> bool:
    """A received request the owner can still accept or decline."""
    return (
        meeting.role == "received"
        and meeting.status == "open"
        and meeting.starts_at > now
        and meeting.created_at > now - REPLY_WITHIN
    )


def went_out(approval: Approval | None) -> bool:
    """Whether a sent request's approval has (or may have) reached the peer."""
    return approval is not None and approval.exec_status in ("executing", "executed")


def never_sent(approval: Approval | None, now: datetime) -> bool:
    """A sent row whose request can no longer go out: its approval is gone,
    rejected, expired or refused (review of #540)."""
    if approval is None:
        return True
    if approval.exec_status in ("refused", "failed"):
        return True
    if approval.status in ("rejected", "expired"):
        return True
    return (
        approval.status == "pending"
        and approval.expires_at is not None
        and approval.expires_at <= now
    )


def _out(db: Session, meeting: FederationMeeting, now: datetime) -> MeetingOut:
    approval = (
        db.get(Approval, meeting.request_approval_id)
        if meeting.request_approval_id
        else None
    )
    shown, reason = meeting.status, meeting.reason
    if meeting.role == "sent" and shown == "open" and never_sent(approval, now):
        # Shown closed: no answer can come for a request that never left.
        shown, reason = "cancelled", "not_sent"
    if meeting.role == "sent":
        ref = f"approval:{meeting.request_approval_id}"
    else:
        ref = f"peer_message:{meeting.message_id}"
    return MeetingOut(
        id=meeting.id,
        role=meeting.role,
        status=shown,
        reason=reason,
        start=meeting.starts_at,
        end=meeting.ends_at,
        created_at=meeting.created_at,
        replied_at=meeting.replied_at,
        ref=ref,
        approval_status=approval.status if approval is not None else None,
        sent=went_out(approval),
        can_answer=answerable(meeting, now),
    )


@router.get("/federation/peers/{peer_id}/meetings", response_model=MeetingsOut)
def meetings_route(
    peer_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> MeetingsOut:
    """The latest meeting requests with this peer, either way."""
    own_peer(db, principal.user_id, peer_id)
    rows = db.scalars(
        select(FederationMeeting)
        .where(
            FederationMeeting.owner_id == principal.user_id,
            FederationMeeting.peer_id == peer_id,
        )
        .order_by(FederationMeeting.created_at.desc(), FederationMeeting.id.desc())
        .limit(SHOWN)
    ).all()
    now = datetime.now(UTC)
    return MeetingsOut(meetings=[_out(db, m, now) for m in rows])


def _latest_answer(
    db: Session, owner_id: uuid.UUID, peer_id: uuid.UUID, now: datetime
) -> PeerMessage | None:
    message: PeerMessage | None = db.scalar(
        select(PeerMessage)
        .where(
            PeerMessage.owner_id == owner_id,
            PeerMessage.peer_id == peer_id,
            PeerMessage.kind == "freebusy_answer",
            PeerMessage.received_at > now - FREE_WITHIN,
        )
        .order_by(PeerMessage.received_at.desc(), PeerMessage.id.desc())
        .limit(1)
    )
    return message


@router.post("/federation/peers/{peer_id}/meetings", response_model=MeetingProposed)
def request_route(
    peer_id: uuid.UUID,
    body: MeetingIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> MeetingProposed:
    """Propose asking the peer's owner to meet at a time that is free in
    the peer's latest busy times. Sent only after the owner signs it."""
    _federation_on(settings)
    owner = principal.user_id
    peer = _active(db, owner, peer_id)
    now = datetime.now(UTC)
    if body.start.tzinfo is None or body.end.tzinfo is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "bad_time")
    start, end = int(body.start.timestamp()), int(body.end.timestamp())
    try:
        check_times(start, end, now)
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "bad_time") from None
    answer = _latest_answer(db, owner, peer.id, now)
    if answer is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "ask_first")
    if not is_free(json.loads(answer.body), start, end):
        raise HTTPException(status.HTTP_409_CONFLICT, "not_free")
    request = MeetingRequest(
        peer_id=peer.id,
        title=HOLD_TITLE,
        start=datetime.fromtimestamp(start, UTC),
        end=datetime.fromtimestamp(end, UTC),
        time_zone=owner_zone(db, owner).key,
    )
    try:
        row = approvals.propose(
            db,
            owner_id=owner,
            actor=principal.actor,
            action=REQUEST,
            payload=request.model_dump(mode="json"),
            summary=(
                "Ask a paired assistant's owner to meet, and add a hold to your "
                "calendar if they accept"
            ),
            target=f"federation_peer:{peer.id}",
            # The busy times the time was chosen from (rule 6).
            source_ref=f"peer_message:{answer.id}",
            now=now,
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    meeting = FederationMeeting(
        owner_id=owner,
        peer_id=peer.id,
        role="sent",
        msg_id=row.id.hex,
        request_approval_id=row.id,
        starts_at=request.start,
        ends_at=request.end,
    )
    db.add(meeting)
    db.flush()
    return MeetingProposed(approval_id=row.id, meeting_id=meeting.id)


def _received(
    db: Session, owner_id: uuid.UUID, meeting_id: uuid.UUID
) -> tuple[FederationMeeting, FederationPeer]:
    meeting = db.scalar(
        select(FederationMeeting)
        .where(
            FederationMeeting.id == meeting_id,
            FederationMeeting.owner_id == owner_id,
        )
        .with_for_update()
    )
    if meeting is None or meeting.role != "received":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    if not answerable(meeting, datetime.now(UTC)):
        raise HTTPException(status.HTTP_409_CONFLICT, "not_open")
    peer = _active(db, owner_id, meeting.peer_id)
    return meeting, peer


@router.post("/federation/meetings/{meeting_id}/accept", response_model=ApprovalOut)
def accept_route(
    meeting_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ApprovalOut:
    """Propose accepting a received request: a hold on this owner's own
    Jarvis calendar, then the reply. Nothing happens until it is signed."""
    _federation_on(settings)
    meeting, peer = _received(db, principal.user_id, meeting_id)
    accept = MeetingAccept(
        meeting_id=meeting.id,
        peer_id=peer.id,
        title=HOLD_TITLE,
        start=meeting.starts_at,
        end=meeting.ends_at,
        time_zone=owner_zone(db, principal.user_id).key,
    )
    try:
        row = approvals.propose(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action=ACCEPT,
            payload=accept.model_dump(mode="json"),
            summary=(
                "Accept a meeting from a paired assistant: a hold on your "
                "calendar, then the reply"
            ),
            target=f"federation_peer:{peer.id}",
            source_ref=f"peer_message:{meeting.message_id}",
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return ApprovalOut(approval_id=row.id)


@router.post("/federation/meetings/{meeting_id}/decline", response_model=ApprovalOut)
def decline_route(
    meeting_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ApprovalOut:
    """Propose declining a received request: the reply only."""
    _federation_on(settings)
    meeting, peer = _received(db, principal.user_id, meeting_id)
    decline = MeetingDecline(meeting_id=meeting.id, peer_id=peer.id)
    try:
        row = approvals.propose(
            db,
            owner_id=principal.user_id,
            actor=principal.actor,
            action=DECLINE,
            payload=decline.model_dump(mode="json"),
            summary="Decline a meeting from a paired assistant",
            target=f"federation_peer:{peer.id}",
            source_ref=f"peer_message:{meeting.message_id}",
        )
    except approvals.ApprovalError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return ApprovalOut(approval_id=row.id)


@router.post(
    "/federation/meetings/{meeting_id}/cancel",
    status_code=status.HTTP_204_NO_CONTENT,
)
def cancel_route(
    meeting_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> Response:
    """Cancel a request this owner proposed, before it is sent. A session is
    enough (stopping must be easy). Once sent it can't be cancelled here:
    the peer may already be adding its hold (review of #540)."""
    meeting = db.scalar(
        select(FederationMeeting)
        .where(
            FederationMeeting.id == meeting_id,
            FederationMeeting.owner_id == principal.user_id,
        )
        .with_for_update()
    )
    if meeting is None or meeting.role != "sent":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    if meeting.status != "open":
        raise HTTPException(status.HTTP_409_CONFLICT, "not_open")
    request = (
        db.get(Approval, meeting.request_approval_id)
        if meeting.request_approval_id
        else None
    )
    if went_out(request):
        # The peer may already be answering, and an accept there writes a
        # hold this side would then refuse (review of #540). Once sent, it
        # can only be answered.
        raise HTTPException(status.HTTP_409_CONFLICT, "already_sent")
    now = datetime.now(UTC)
    meeting.status = "cancelled"
    meeting.reason = "by_owner"
    if request is not None and request.status == "pending":
        # Not yet signed: the proposal ends too. (Signed but not yet sent:
        # the executor refuses it, the meeting being no longer open.)
        with contextlib.suppress(approvals.ApprovalError):  # expired meanwhile
            approvals.reject(db, principal, request.id)
    audit.append(
        db,
        owner_id=principal.user_id,
        actor=principal.actor,
        action="federation.meeting_cancelled",
        target=f"federation_meeting:{meeting.id}",
        details={},
        now=now,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
