"""Send one envelope to a paired assistant (Phase 10 slice 2, ADR 0034).

Run by the executor after it has verified the owner's signed approval
(rule 1); nothing else sends. The envelope is sealed to the peer's key and
signed with the owner's identity, then POSTed as an A2A 1.0 ``SendMessage``
to the peer's inbox through the ``federation`` egress purpose, which allows
only that peer's host for the duration of the send.

The message id is the approval id, so one approval can't deliver a message
twice. If the peer stored the message but its answer was lost, the approval
ends ``failed`` (the peer's single generic refusal can't say "already
delivered"); the owner sees that and decides whether to send again.

A peer under the owner's **own** tailnet name is refused: the sidecar's
proxy resolves every name on the owner's tailnet, so a peer origin there
would reach the owner's own devices (review of slice 2).
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.actions import FederationMessage
from jarvis_core.db.models import FederationPeer
from jarvis_core.federation import identity_for
from jarvis_executor.google_write import WriteError
from jarvis_federation.card import INBOX_PATH
from jarvis_federation.envelope import seal_envelope
from jarvis_federation.keys import IdentityError, PublicIdentity
from jarvis_guardian import egress

TIMEOUT = 20.0
MAX_ANSWER_BYTES = 4096
Factory = Callable[[], Any]


def _default_client() -> Any:
    return egress.client(egress.Purpose.FEDERATION, timeout=TIMEOUT)


class FederationSender:
    """Sends envelopes through the ``federation`` purpose. ``client`` lets
    tests swap the network layer *below* the egress checks."""

    def __init__(self, client: Factory | None = None) -> None:
        self._client = client or _default_client

    def send_message(
        self,
        factory: sessionmaker[Session],
        owner_id: uuid.UUID,
        approval_id: uuid.UUID,
        typed: FederationMessage,
        now: datetime,
        own_origin: str | None = None,
    ) -> str:
        """Send ``typed`` to its peer. Returns the message id; raises
        :class:`WriteError` with a short code on anything else."""
        with factory() as db:
            peer = db.get(FederationPeer, typed.peer_id)
            if peer is None or peer.owner_id != owner_id or peer.status != "active":
                raise WriteError("no_peer")
            me = identity_for(db, owner_id)
            if me is None:
                raise WriteError("no_identity")
            try:
                their = PublicIdentity(peer.signing_public, peer.encryption_public)
            except IdentityError:
                raise WriteError("bad_peer_key") from None
            origin, mine, theirs = peer.origin, peer.my_handle, peer.their_handle
        msg_id = approval_id.hex
        wire = seal_envelope(
            kind="message",
            payload={"text": typed.text},
            sender=me,
            sender_handle=mine,
            recipient=their,
            recipient_handle=theirs,
            now=int(now.timestamp()),
            msg_id=msg_id,
        )
        host = urlsplit(origin).hostname or ""
        if own_origin is None:
            # Without its own origin this instance can't tell which names are
            # on its own tailnet, so it doesn't send at all (review of #323).
            raise WriteError("federation_off")
        if _own_tailnet(host, own_origin):
            raise WriteError("own_tailnet")
        body = _rpc(wire, msg_id)
        try:
            with egress.sending_to([host]), self._client() as client:
                response = client.post(f"https://{host}{INBOX_PATH}", json=body)
        except egress.HTTPError as exc:
            raise WriteError(f"transport_{type(exc).__name__}"[:64]) from None
        if not _accepted(response):
            raise WriteError("peer_refused")
        return msg_id


def _rpc(wire: bytes, msg_id: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": msg_id,
                "role": "agent",
                "parts": [{"data": {"envelope": base64.b64encode(wire).decode()}}],
            }
        },
    }


def _own_tailnet(host: str, own_origin: str | None) -> bool:
    """Whether ``host`` is on this instance's own tailnet (the same
    ``<tailnet>.ts.net`` domain as its federation origin)."""
    own = (urlsplit(own_origin).hostname or "") if own_origin else ""
    if not own.endswith(egress.TAILNET_SUFFIX) or own.count(".") < 2:
        return False
    domain = own.split(".", 1)[1]  # tail1234.ts.net
    host = host.lower().rstrip(".")
    return host == domain or host.endswith("." + domain)


def _accepted(response: Any) -> bool:
    if response.status_code != 200 or len(response.content) > MAX_ANSWER_BYTES:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("result") == {"status": "accepted"}
