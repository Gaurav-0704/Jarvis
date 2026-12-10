"""The federation inbox (Phase 10 slice 2, ADR 0034 decision 3).

``POST /federation/inbox`` takes the A2A 1.0 JSON-RPC method ``SendMessage``
with one ``data`` part holding the base64 envelope. The envelope is the
authentication (rule 13): a sender that isn't a paired peer, or whose
signature fails, gets nothing. No session is accepted or needed.

* **One answer for every refusal** (ADR 0034 section 2): HTTP 400 with the
  same JSON-RPC error, whatever went wrong, so an old envelope can't be
  used to learn whether a pairing still exists. The specific code goes to
  the log only (a fixed code, no handles or text).
* **Seen ids are committed on their own** (#303), before anything else is
  written, so a failure later in processing can't let the same envelope in
  twice.
* **Quarantine (rule 7):** the payload is untrusted. It is stored sealed
  (the message body column); only code-derived fields are plain. Nothing on
  this route calls a model. Its ref is ``peer_message:<id>``, untrusted to
  the verification desk.
* Only the kinds this build implements are accepted; the rest of the closed
  list arrives with the later parts of slice 4.
* Free/busy (slice 4c): a ``freebusy_query`` (an empty payload) is stored
  and queued for the executor, which answers only under the owner's standing
  approval for that peer. A ``freebusy_answer`` is accepted only for a query
  this owner sent that peer in the last day, once, in the strict shape of
  :func:`jarvis_core.federation_freebusy.parse_answer`.
* Meetings (slice 4d): a ``meeting_request`` (the times only) is stored and
  shown; it adds nothing by itself. A ``meeting_reply`` is accepted only for
  a request this owner signed and sent to that peer, once, in time; an
  accept queues the hold on this owner's calendar for the executor.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import (
    approvals,
    audit,
    federation_freebusy,
    federation_lists,
    federation_meetings,
    jobs,
)
from jarvis_core.actions import peer_name
from jarvis_core.auth.ratelimit import FEDERATION_INBOX, rate_limited
from jarvis_core.db.models import (
    Approval,
    FederationMeeting,
    FederationPeer,
    FederationRevokedKey,
    FederationSeenMessage,
    FreeBusyAnswer,
    PeerMessage,
    SharedListChange,
)
from jarvis_core.federation import identity_for, on_federation_host
from jarvis_core.federation_pairing import PEER_ACTIONS
from jarvis_core.untrusted.invisible import strip_invisible
from jarvis_federation.card import INBOX_PATH
from jarvis_federation.envelope import (
    KINDS,
    MAX_ENVELOPE_BYTES,
    WINDOW_SECONDS,
    Opened,
    Peer,
    Recipient,
    Refused,
    open_envelope,
)
from jarvis_federation.keys import IdentityError, PublicIdentity, verify_handover

logger = logging.getLogger(__name__)
router = APIRouter()

ACTOR = "system"
# Kinds each level may send (D5). Partner adds shared lists.
LEVEL_KINDS: dict[str, frozenset[str]] = {
    "friend": frozenset(KINDS - {"list_change"}),
    "partner": frozenset(KINDS),
}
# Kinds this build handles; the others are refused until their slice.
IMPLEMENTED_KINDS: frozenset[str] = frozenset(
    {
        "message",
        "unpaired",
        "key_rotation",
        "freebusy_query",
        "freebusy_answer",
        "meeting_request",
        "meeting_reply",
        "list_change",
    }
)
# All a pending pairing (redeemer side) accepts: the inviter's acceptance.
PENDING_KINDS: frozenset[str] = frozenset({"pair_accept"})
MAX_TEXT = 4000
# Messages accepted from one peer per hour, counted after the signature
# check, so no one else can use up a peer's allowance. (Per address, every
# peer arrives from the federation node: the per-peer count is what holds.)
PEER_PER_HOUR = 30
# The JSON-RPC wrapper around a base64 envelope (4/3 of 64 KiB plus room).
MAX_BODY_BYTES = 96 * 1024
REFUSED = {
    "jsonrpc": "2.0",
    "id": None,
    "error": {"code": -32000, "message": "refused"},
}


class CommittingReplayGuard:
    """Seen ids for one owner, each committed in its own transaction (#303):
    a failure after this point can't roll the id back."""

    def __init__(self, factory: sessionmaker[Session], owner_id: uuid.UUID) -> None:
        self._factory = factory
        self._owner_id = owner_id

    def remember(self, sender: str, msg_id: str, expires_at: int) -> bool:
        stmt = (
            pg_insert(FederationSeenMessage)
            .values(
                id=uuid.uuid4(),
                owner_id=self._owner_id,
                sender=sender,
                msg_id=msg_id,
                expires_at=datetime.fromtimestamp(expires_at, UTC),
            )
            .on_conflict_do_nothing(constraint="uq_federation_seen")
            .returning(FederationSeenMessage.id)
        )
        with self._factory() as db, db.begin():
            return db.execute(stmt).first() is not None


def _peer_row(
    db: Session, my_handle: str, now: datetime, *, lock: bool = False
) -> FederationPeer | None:
    """The pairing addressed by ``my_handle``: active, or pending and not
    yet expired."""
    stmt = select(FederationPeer).where(
        FederationPeer.my_handle == my_handle,
        FederationPeer.status.in_(("active", "pending")),
    )
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is None:
        return None
    if row.status == "pending" and (row.expires_at is None or row.expires_at <= now):
        return None
    return row


def _allowed(row: FederationPeer) -> frozenset[str]:
    """What this peer may send now. A pending pairing on the redeemer's side
    accepts only the inviter's ``pair_accept``; nothing at all on the
    inviter's side (it confirms locally). Active: its level's kinds that
    this build handles."""
    if row.status == "pending":
        return PENDING_KINDS if row.role == "redeemer" else frozenset()
    return LEVEL_KINDS[row.level] & IMPLEMENTED_KINDS


def _message_text(payload: dict[str, Any]) -> tuple[str, int]:
    """The text of a ``message`` payload (exactly ``{"text": <1-4000
    chars>}``) with hidden characters removed (#440), and how many were."""
    text = payload.get("text")
    if set(payload) != {"text"} or not isinstance(text, str):
        raise Refused("bad_payload")
    if len(text) > MAX_TEXT:
        raise Refused("bad_payload")
    shown, removed = strip_invisible(text)
    if not shown.strip():
        raise Refused("bad_payload")
    return shown, removed


def receive(factory: sessionmaker[Session], wire: bytes, now: datetime) -> uuid.UUID:
    """Open ``wire`` and act on it by kind. Returns the id of what it
    stored or changed; raises :class:`Refused` (with a code for the log) on
    anything else."""
    with factory() as db:

        def recipient(to: str) -> Recipient | None:
            row = _peer_row(db, to, now)
            if row is None:
                return None
            identity = identity_for(db, row.owner_id)
            if identity is None:
                return None
            return Recipient(identity, CommittingReplayGuard(factory, row.owner_id))

        def peer(to: str, frm: str) -> Peer | None:
            row = _peer_row(db, to, now)
            if row is None or row.their_handle != frm:
                return None
            try:
                public = PublicIdentity(row.signing_public, row.encryption_public)
            except IdentityError:
                return None
            return Peer(public, _allowed(row))

        opened: Opened = open_envelope(
            wire, recipient=recipient, peer=peer, now=int(now.timestamp())
        )
        # Locked, so concurrent envelopes from one peer can't all pass the
        # hourly count or race a state change (review of slice 2).
        row = _peer_row(db, opened.header.recipient, now, lock=True)
        if row is None or opened.header.kind not in _allowed(row):
            raise Refused("unknown_peer")  # changed since the check
        kind = opened.header.kind
        if kind == "message":
            done = _store_message(db, row, opened, now)
        elif kind == "freebusy_query":
            done = _freebusy_query(db, row, opened, now)
        elif kind == "freebusy_answer":
            done = _freebusy_answer(db, row, opened, now)
        elif kind == "meeting_request":
            done = _meeting_request(db, row, opened, now)
        elif kind == "meeting_reply":
            done = _meeting_reply(db, row, opened, now)
        elif kind == "list_change":
            done = _list_change(db, row, opened, now)
        elif kind == "pair_accept":
            done = _accept(db, row, opened.payload)
        elif kind == "unpaired":
            done = _unpaired(db, row, opened.payload, now)
        else:  # key_rotation
            done = _rotated(db, row, opened.payload, opened.header.sent_at)
        db.commit()
        return done


def _peer_rate(db: Session, row: FederationPeer, now: datetime) -> None:
    """Refuse past the peer's hourly allowance (every stored kind counts)."""
    recent = db.scalar(
        select(func.count())
        .select_from(PeerMessage)
        .where(
            PeerMessage.peer_id == row.id,
            PeerMessage.received_at > now - timedelta(hours=1),
        )
    )
    if (recent or 0) >= PEER_PER_HOUR:
        raise Refused("peer_rate")


def _received(
    db: Session, row: FederationPeer, message: PeerMessage, **details: object
) -> None:
    audit.append(
        db,
        owner_id=row.owner_id,
        actor=ACTOR,
        action="federation.received",
        target=f"peer_message:{message.id}",
        details={
            "peer": audit.ref(f"federation_peer:{row.id}"),
            "kind": message.kind,
            **details,
        },
    )


def _freebusy_query(
    db: Session, row: FederationPeer, opened: Opened, now: datetime
) -> uuid.UUID:
    """A peer asks when this owner is busy. Stored and queued; whether it is
    answered is the executor's check against the owner's standing approval
    (no approval, no answer). Nothing about the owner is read here."""
    try:
        federation_freebusy.parse_query(opened.payload)
    except ValueError:
        raise Refused("bad_payload") from None
    _peer_rate(db, row, now)
    message = PeerMessage(
        owner_id=row.owner_id,
        peer_id=row.id,
        msg_id=opened.header.msg_id,
        kind="freebusy_query",
        sent_at=datetime.fromtimestamp(opened.header.sent_at, UTC),
        body="{}",
        word_count=0,
        read_status="skipped",
    )
    db.add(message)
    db.flush()
    answer = FreeBusyAnswer(owner_id=row.owner_id, peer_id=row.id, query_id=message.id)
    db.add(answer)
    db.flush()
    jobs.enqueue(db, owner_id=row.owner_id, kind="freebusy_answer", key=str(answer.id))
    _received(db, row, message, answer=audit.ref(f"freebusy_answer:{answer.id}"))
    return message.id


def _freebusy_answer(
    db: Session, row: FederationPeer, opened: Opened, now: datetime
) -> uuid.UUID:
    """The peer's answer to this owner's query: its message id is the
    query's (the query approval's id), so only a query this owner approved
    and sent to this peer in the last day is answered, and only once."""
    try:
        asked = uuid.UUID(hex=opened.header.msg_id)
    except ValueError:
        raise Refused("unasked") from None
    query = db.get(Approval, asked)
    if (
        query is None
        or query.owner_id != row.owner_id
        or query.action != federation_freebusy.QUERY
        # ``executing``: the peer can answer before the asking side has
        # recorded the send (review of slice 4c); its id is spent either way.
        or query.exec_status not in ("executing", "executed")
        or query.exec_started_at is None
        or query.exec_started_at < now - federation_freebusy.ANSWER_WITHIN
        or not approvals.names_peer(query, row.id)
    ):
        raise Refused("unasked")
    already = db.scalar(
        select(func.count())
        .select_from(PeerMessage)
        .where(
            PeerMessage.owner_id == row.owner_id,
            PeerMessage.peer_id == row.id,
            PeerMessage.msg_id == opened.header.msg_id,
        )
    )
    if already:
        raise Refused("answered")
    try:
        body = federation_freebusy.parse_answer(opened.payload, now)
    except ValueError:
        raise Refused("bad_payload") from None
    _peer_rate(db, row, now)
    message = PeerMessage(
        owner_id=row.owner_id,
        peer_id=row.id,
        msg_id=opened.header.msg_id,
        kind="freebusy_answer",
        sent_at=datetime.fromtimestamp(opened.header.sent_at, UTC),
        body=json.dumps(body),
        word_count=0,
        read_status="skipped",
    )
    db.add(message)
    db.flush()
    _received(
        db, row, message, blocks=len(body["busy"]), query=audit.ref(f"approval:{asked}")
    )
    return message.id


def _meeting_request(
    db: Session, row: FederationPeer, opened: Opened, now: datetime
) -> uuid.UUID:
    """A peer asks this owner to meet. Stored and shown; it adds nothing by
    itself: only the owner's signed accept makes a hold (slice 4d)."""
    try:
        start, end = federation_meetings.parse_request(opened.payload, now)
    except ValueError:
        raise Refused("bad_payload") from None
    taken = db.scalar(
        select(func.count())
        .select_from(FederationMeeting)
        .where(
            FederationMeeting.owner_id == row.owner_id,
            FederationMeeting.peer_id == row.id,
            FederationMeeting.msg_id == opened.header.msg_id,
        )
    )
    if taken:
        # The id of a request this owner sent (review of slice 4d).
        raise Refused("duplicate")
    pending = db.scalar(
        select(func.count())
        .select_from(FederationMeeting)
        .where(
            FederationMeeting.owner_id == row.owner_id,
            FederationMeeting.peer_id == row.id,
            FederationMeeting.role == "received",
            FederationMeeting.status == "open",
            FederationMeeting.starts_at > now,
        )
    )
    if (pending or 0) >= federation_meetings.MAX_OPEN:
        raise Refused("too_many_open")  # review of #540
    _peer_rate(db, row, now)
    message = PeerMessage(
        owner_id=row.owner_id,
        peer_id=row.id,
        msg_id=opened.header.msg_id,
        kind="meeting_request",
        sent_at=datetime.fromtimestamp(opened.header.sent_at, UTC),
        body=json.dumps({"start": start, "end": end}),
        word_count=0,
        read_status="skipped",
    )
    db.add(message)
    db.flush()
    meeting = FederationMeeting(
        owner_id=row.owner_id,
        peer_id=row.id,
        role="received",
        msg_id=opened.header.msg_id,
        message_id=message.id,
        starts_at=datetime.fromtimestamp(start, UTC),
        ends_at=datetime.fromtimestamp(end, UTC),
    )
    db.add(meeting)
    db.flush()
    _received(db, row, message, meeting=audit.ref(f"federation_meeting:{meeting.id}"))
    return message.id


def _meeting_reply(
    db: Session, row: FederationPeer, opened: Opened, now: datetime
) -> uuid.UUID:
    """The peer's owner answered this owner's request. Its message id is the
    request's, so it matches only a request this owner signed and sent to
    this peer; once, in time, before the meeting starts. An accept queues
    the hold on this owner's calendar, which the executor makes only after
    re-verifying the signed request."""
    meeting = db.scalar(
        select(FederationMeeting)
        .where(
            FederationMeeting.owner_id == row.owner_id,
            FederationMeeting.peer_id == row.id,
            FederationMeeting.role == "sent",
            FederationMeeting.msg_id == opened.header.msg_id,
        )
        .with_for_update()
    )
    request = (
        db.get(Approval, meeting.request_approval_id)
        if meeting is not None and meeting.request_approval_id is not None
        else None
    )
    if (
        meeting is None
        or request is None
        or request.owner_id != row.owner_id
        or request.action != federation_meetings.REQUEST
        # ``executing``: the reply can beat the asking side's own record of
        # the send (as for free/busy answers).
        or request.exec_status not in ("executing", "executed")
        or request.exec_started_at is None
        or not approvals.names_peer(request, row.id)
    ):
        raise Refused("unasked")
    if meeting.status != "open":
        raise Refused("answered")
    window = federation_meetings.REPLY_WITHIN + federation_meetings.REPLY_SLACK
    if request.exec_started_at < now - window or meeting.starts_at <= now:
        raise Refused("too_late")
    try:
        accepted = federation_meetings.parse_reply(opened.payload)
    except ValueError:
        raise Refused("bad_payload") from None
    _peer_rate(db, row, now)
    message = PeerMessage(
        owner_id=row.owner_id,
        peer_id=row.id,
        msg_id=opened.header.msg_id,
        kind="meeting_reply",
        sent_at=datetime.fromtimestamp(opened.header.sent_at, UTC),
        body=json.dumps({"accepted": accepted}),
        word_count=0,
        read_status="skipped",
    )
    db.add(message)
    db.flush()
    meeting.status = "accepted" if accepted else "declined"
    meeting.replied_at = now
    if accepted:
        jobs.enqueue(
            db, owner_id=row.owner_id, kind="meeting_hold", key=str(meeting.id)
        )
    _received(
        db,
        row,
        message,
        accepted=accepted,
        meeting=audit.ref(f"federation_meeting:{meeting.id}"),
    )
    return message.id


def _list_change(
    db: Session, row: FederationPeer, opened: Opened, now: datetime
) -> uuid.UUID:
    """A Partner peer's change to a shared list (slice 4e). Stored sealed
    and shown; it changes nothing by itself: only the owner's signed apply
    writes it to the owner's copy."""
    try:
        change, hidden = federation_lists.parse_change(opened.payload)
    except ValueError:
        raise Refused("bad_payload") from None
    pending = db.scalar(
        select(func.count())
        .select_from(SharedListChange)
        .where(
            SharedListChange.owner_id == row.owner_id,
            SharedListChange.peer_id == row.id,
            SharedListChange.status == "open",
        )
    )
    if (pending or 0) >= federation_lists.MAX_OPEN:
        raise Refused("too_many_open")
    _peer_rate(db, row, now)
    message = PeerMessage(
        owner_id=row.owner_id,
        peer_id=row.id,
        msg_id=opened.header.msg_id,
        kind="list_change",
        sent_at=datetime.fromtimestamp(opened.header.sent_at, UTC),
        body=json.dumps(change.wire(), ensure_ascii=False),
        word_count=0,
        read_status="skipped",
    )
    db.add(message)
    db.flush()
    stored = SharedListChange(
        owner_id=row.owner_id,
        peer_id=row.id,
        message_id=message.id,
        list_id=change.list_id,
    )
    db.add(stored)
    db.flush()
    _received(
        db,
        row,
        message,
        change=audit.ref(f"shared_list_change:{stored.id}"),
        ops=len(change.ops),
        hidden_removed=hidden,
    )
    return message.id


def _store_message(
    db: Session, row: FederationPeer, opened: Opened, now: datetime
) -> uuid.UUID:
    text, hidden = _message_text(opened.payload)
    _peer_rate(db, row, now)
    message = PeerMessage(
        owner_id=row.owner_id,
        peer_id=row.id,
        msg_id=opened.header.msg_id,
        kind=opened.header.kind,
        sent_at=datetime.fromtimestamp(opened.header.sent_at, UTC),
        body=json.dumps({"text": text}, ensure_ascii=False),
        word_count=len(text.split()),
        # Only messages go to the quarantined reader (slice 4b).
        read_status="pending" if opened.header.kind == "message" else "skipped",
    )
    db.add(message)
    db.flush()
    if message.read_status == "pending":
        jobs.enqueue(
            db, owner_id=row.owner_id, kind="peer_read", key=f"msg-{message.id}"
        )
    audit.append(
        db,
        owner_id=row.owner_id,
        actor=ACTOR,
        action="federation.received",
        target=f"peer_message:{message.id}",
        details={
            "peer": audit.ref(f"federation_peer:{row.id}"),
            "kind": opened.header.kind,
            "words": message.word_count,
            "hidden_removed": hidden,
        },
    )
    return message.id


def _accept(db: Session, row: FederationPeer, payload: dict[str, Any]) -> uuid.UUID:
    """The inviter accepted: the redeemer's pending pairing becomes active.
    The inviter's chosen name is untrusted text, kept sealed."""
    if set(payload) - {"name"}:
        raise Refused("bad_payload")
    try:
        name = peer_name(payload.get("name"))
    except ValueError:
        raise Refused("bad_payload") from None
    row.status = "active"
    row.display_name = name
    row.verification_number = None
    row.expires_at = None
    audit.append(
        db,
        owner_id=row.owner_id,
        actor=ACTOR,
        action="federation.paired",
        target=f"federation_peer:{row.id}",
        details={"level": row.level},
    )
    return row.id


def _unpaired(
    db: Session, row: FederationPeer, payload: dict[str, Any], now: datetime
) -> uuid.UUID:
    """The peer unpaired and told us: unpair on this side too (D10)."""
    if payload:
        raise Refused("bad_payload")
    peer_id = row.id
    for action in PEER_ACTIONS:
        approvals.withdraw_open(db, row.owner_id, ACTOR, action, now, peer_id=peer_id)
    audit.append(
        db,
        owner_id=row.owner_id,
        actor=ACTOR,
        action="federation.unpaired_by_peer",
        target=f"federation_peer:{peer_id}",
        details={},
    )
    db.delete(row)
    return peer_id


def _rotated(
    db: Session, row: FederationPeer, payload: dict[str, Any], sent_at: int
) -> uuid.UUID:
    """A key hand-over (#302): signed by the key we know, dated within the
    envelope's time window, newer than the last one accepted, and never back
    to a key the peer rotated away from."""
    if set(payload) != {"statement", "signature"}:
        raise Refused("bad_payload")
    try:
        statement = base64.b64decode(payload["statement"], validate=True)
        signature = base64.b64decode(payload["signature"], validate=True)
        old = PublicIdentity(row.signing_public, row.encryption_public)
        new = verify_handover(old, statement, signature)
        at = datetime.strptime(
            json.loads(statement)["at"], "%Y-%m-%dT%H:%M:%SZ"
        ).replace(tzinfo=UTC)
    except (ValueError, TypeError, KeyError, IdentityError):
        raise Refused("bad_handover") from None
    if abs(at.timestamp() - sent_at) > WINDOW_SECONDS:
        # Review of #352: a stolen old key could otherwise sign a far-future
        # hand-over, and every genuine rotation after it would be "old".
        raise Refused("bad_handover")
    if row.handover_at is not None and at <= row.handover_at:
        raise Refused("old_handover")
    revoked = db.scalar(
        select(func.count())
        .select_from(FederationRevokedKey)
        .where(
            FederationRevokedKey.peer_id == row.id,
            FederationRevokedKey.signing_public == new.signing,
        )
    )
    if revoked:
        raise Refused("revoked_key")
    db.add(
        FederationRevokedKey(
            owner_id=row.owner_id,
            peer_id=row.id,
            signing_public=row.signing_public,
            encryption_public=row.encryption_public,
        )
    )
    row.signing_public = new.signing
    row.encryption_public = new.encryption
    row.fingerprint = new.fingerprint
    row.handover_at = at
    audit.append(
        db,
        owner_id=row.owner_id,
        actor=ACTOR,
        action="federation.peer_rotated",
        target=f"federation_peer:{row.id}",
        details={},
    )
    return row.id


def _envelope_from(body: bytes) -> bytes:
    """The envelope bytes from a JSON-RPC ``SendMessage`` request, or
    :class:`Refused`."""
    try:
        req = json.loads(body)
        if not (
            isinstance(req, dict)
            and req.get("jsonrpc") == "2.0"
            and req.get("method") == "SendMessage"
        ):
            raise ValueError
        parts = req["params"]["message"]["parts"]
        if not isinstance(parts, list) or len(parts) != 1:
            raise ValueError
        data = parts[0]["data"]
        if not isinstance(data, dict) or set(data) != {"envelope"}:
            raise ValueError
        wire = base64.b64decode(data["envelope"], validate=True)
    except (ValueError, KeyError, TypeError, RecursionError, binascii.Error):
        raise Refused("malformed") from None
    if len(wire) > MAX_ENVELOPE_BYTES:
        raise Refused("too_large")
    return wire


def _refused(code: str) -> JSONResponse:
    logger.info("federation envelope refused", extra={"code": code})
    return JSONResponse(REFUSED, status_code=400)


@router.post(INBOX_PATH, dependencies=[Depends(rate_limited(FEDERATION_INBOX))])
async def inbox(request: Request) -> JSONResponse:
    """Accept one envelope from a paired peer. Every refusal looks the same
    on the network."""
    settings = request.app.state.settings
    if settings.federation_origin is None or not on_federation_host(
        request, settings.federation_origin
    ):
        return _refused("not_federation_host")
    declared = request.headers.get("content-length")
    if declared is None or not declared.isdigit() or int(declared) > MAX_BODY_BYTES:
        return _refused("too_large")
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return _refused("too_large")
    try:
        wire = _envelope_from(body)
        factory: sessionmaker[Session] = request.app.state.session_factory
        from anyio import to_thread

        await to_thread.run_sync(receive, factory, wire, datetime.now(UTC))
    except Refused as refused:
        return _refused(refused.code)
    except Exception as exc:  # any failure looks the same on the network
        logger.warning("federation inbox failed", extra={"error": type(exc).__name__})
        return _refused("internal")
    return JSONResponse(
        {"jsonrpc": "2.0", "id": None, "result": {"status": "accepted"}}
    )
