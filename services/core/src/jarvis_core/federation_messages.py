"""The owner's view of messages with other assistants (Phase 10 slice 4a).

- ``GET /federation/messages``: messages received from paired assistants,
  newest first. Their text is untrusted (rule 7, ADR 0014): it is returned
  as data for the app to show in quotes, and no model reads it here (the
  quarantined reader is slice 4b).
- ``POST /federation/peers/{peer_id}/messages``: a ``federation.message``
  proposal. Nothing is sent until the owner approves it with a passkey; the
  executor seals and sends it (rule 1), with outbound DLP at proposal and
  again before sending (ADR 0022 D5).
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, tuple_

from jarvis_core.actions import MAX_PEER_TEXT
from jarvis_core.auth.deps import (
    CurrentPrincipal,
    DbSession,
    SettingsDep,
    require_principal,
)
from jarvis_core.db.models import FederationPeer, PeerMessage
from jarvis_core.federation_pairing import ApprovalOut, own_peer, propose

router = APIRouter(dependencies=[Depends(require_principal)])
PAGE = 50


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=MAX_PEER_TEXT)


class PeerMessageOut(BaseModel):
    """One received message. ``text`` is the peer's words, untrusted: the
    app shows it quoted and never as instructions."""

    id: uuid.UUID
    peer_id: uuid.UUID
    peer_name: str | None
    sent_at: datetime
    received_at: datetime
    words: int
    text: str
    untrusted: bool = True


def _text(body: str) -> str:
    try:
        value = json.loads(body).get("text")
    except (ValueError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


@router.get("/federation/messages", response_model=list[PeerMessageOut])
def messages_route(
    principal: CurrentPrincipal,
    db: DbSession,
    peer_id: uuid.UUID | None = None,
    before: datetime | None = None,
    before_id: uuid.UUID | None = None,
) -> list[PeerMessageOut]:
    """Received messages, newest first, at most 50 a page. For the next
    page pass the last message's ``received_at`` as ``before`` and its
    ``id`` as ``before_id``: the (received_at, id) keyset, so messages
    with the same time at a page boundary are neither skipped nor repeated."""
    query = (
        # Whole rows, not columns: sealed fields are opened on load only.
        select(PeerMessage, FederationPeer)
        .join(FederationPeer, FederationPeer.id == PeerMessage.peer_id)
        .where(
            PeerMessage.owner_id == principal.user_id,
            FederationPeer.owner_id == principal.user_id,
            PeerMessage.kind == "message",
        )
        .order_by(PeerMessage.received_at.desc(), PeerMessage.id.desc())
        .limit(PAGE)
    )
    if peer_id is not None:
        query = query.where(PeerMessage.peer_id == peer_id)
    if before is not None and before_id is not None:
        query = query.where(
            tuple_(PeerMessage.received_at, PeerMessage.id) < tuple_(before, before_id)
        )
    elif before is not None:
        query = query.where(PeerMessage.received_at < before)
    rows: list[Any] = list(db.execute(query).all())
    return [
        PeerMessageOut(
            id=m.id,
            peer_id=m.peer_id,
            peer_name=peer.display_name,
            sent_at=m.sent_at,
            received_at=m.received_at,
            words=m.word_count,
            text=_text(m.body),
        )
        for m, peer in rows
    ]


@router.post("/federation/peers/{peer_id}/messages", response_model=ApprovalOut)
def send_route(
    peer_id: uuid.UUID,
    body: MessageIn,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: SettingsDep,
) -> ApprovalOut:
    """Write to a paired assistant: a ``federation.message`` proposal for
    the owner to approve with a passkey. Refused up front when federation is
    off, like the pairing routes, so no card is made that could never send."""
    if settings.federation_origin is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "federation_off")
    peer = own_peer(db, principal.user_id, peer_id)
    if peer.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "not_active")
    if not body.text.strip():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "blank")
    return ApprovalOut(
        approval_id=propose(
            db,
            principal.user_id,
            "federation.message",
            {"peer_id": str(peer.id), "text": body.text},
            "Send a message to a paired assistant",
        )
    )
