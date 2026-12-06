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
* Only the kinds this slice implements are accepted (``message``); the rest
  of the closed list arrives with slices 3 and 4.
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

from jarvis_core import audit
from jarvis_core.auth.ratelimit import FEDERATION_INBOX, rate_limited
from jarvis_core.db.models import FederationPeer, FederationSeenMessage, PeerMessage
from jarvis_core.federation import identity_for, on_federation_host
from jarvis_federation.card import INBOX_PATH
from jarvis_federation.envelope import (
    KINDS,
    MAX_ENVELOPE_BYTES,
    Opened,
    Peer,
    Recipient,
    Refused,
    open_envelope,
)
from jarvis_federation.keys import IdentityError, PublicIdentity

logger = logging.getLogger(__name__)
router = APIRouter()

ACTOR = "system"
# Kinds each level may send (D5). Partner adds shared lists.
LEVEL_KINDS: dict[str, frozenset[str]] = {
    "friend": frozenset(KINDS - {"list_change"}),
    "partner": frozenset(KINDS),
}
# Kinds this build handles; the others are refused until their slice.
IMPLEMENTED_KINDS: frozenset[str] = frozenset({"message"})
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


def _peer_row(db: Session, my_handle: str) -> FederationPeer | None:
    return db.scalar(
        select(FederationPeer).where(
            FederationPeer.my_handle == my_handle, FederationPeer.status == "active"
        )
    )


def _message_text(payload: dict[str, Any]) -> str:
    """The text of a ``message`` payload: exactly ``{"text": <1-4000 chars>}``."""
    text = payload.get("text")
    if set(payload) != {"text"} or not isinstance(text, str):
        raise Refused("bad_payload")
    if not text.strip() or len(text) > MAX_TEXT:
        raise Refused("bad_payload")
    return text


def receive(factory: sessionmaker[Session], wire: bytes, now: datetime) -> uuid.UUID:
    """Open ``wire`` and store it. Returns the new message's id; raises
    :class:`Refused` (with a code for the log) on anything else."""
    with factory() as db:

        def recipient(to: str) -> Recipient | None:
            row = _peer_row(db, to)
            if row is None:
                return None
            identity = identity_for(db, row.owner_id)
            if identity is None:
                return None
            return Recipient(identity, CommittingReplayGuard(factory, row.owner_id))

        def peer(to: str, frm: str) -> Peer | None:
            row = _peer_row(db, to)
            if row is None or row.their_handle != frm:
                return None
            try:
                public = PublicIdentity(row.signing_public, row.encryption_public)
            except IdentityError:
                return None
            return Peer(public, LEVEL_KINDS[row.level] & IMPLEMENTED_KINDS)

        opened: Opened = open_envelope(
            wire, recipient=recipient, peer=peer, now=int(now.timestamp())
        )
        # Locked, so concurrent envelopes from one peer can't all pass the
        # hourly count (review of slice 2).
        row = db.scalar(
            select(FederationPeer)
            .where(
                FederationPeer.my_handle == opened.header.recipient,
                FederationPeer.status == "active",
            )
            .with_for_update()
        )
        if row is None:  # unpaired between the check and now
            raise Refused("unknown_peer")
        text = _message_text(opened.payload)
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
        message = PeerMessage(
            owner_id=row.owner_id,
            peer_id=row.id,
            msg_id=opened.header.msg_id,
            kind=opened.header.kind,
            sent_at=datetime.fromtimestamp(opened.header.sent_at, UTC),
            body=json.dumps({"text": text}, ensure_ascii=False),
            word_count=len(text.split()),
        )
        db.add(message)
        db.flush()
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
            },
        )
        db.commit()
        return message.id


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
