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
import json
import logging
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core.actions import (
    FederationAccept,
    FederationMessage,
    FederationPair,
    FederationUnpairNotice,
)
from jarvis_core.db.models import FederationInvite, FederationPeer
from jarvis_core.federation import (
    ensure_identity,
    identity_for,
    replace_identity,
    stage_next_identity,
)
from jarvis_core.federation_pairing import (
    PAIR_PATH,
    PENDING_TTL,
    peer_origin_problem,
    pending_pairings,
)
from jarvis_executor.google_write import WriteError
from jarvis_federation.card import INBOX_PATH, check_origin
from jarvis_federation.envelope import new_handle, seal_envelope
from jarvis_federation.keys import Identity, IdentityError, PublicIdentity, handover
from jarvis_federation.pairing import (
    InviteError,
    commitment,
    compact_fingerprint,
    invite_key,
    new_nonce,
    parse_invite,
    request_mac,
    verification_number,
)
from jarvis_guardian import egress

logger = logging.getLogger(__name__)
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

    @property
    def client(self) -> Factory:
        """The client factory (for the pairing, unpairing and rotation
        steps below)."""
        return self._client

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
        return self.send_kind(
            factory,
            owner_id,
            typed.peer_id,
            kind="message",
            payload={"text": typed.text},
            msg_id=approval_id.hex,
            now=now,
            own_origin=own_origin,
        )

    def send_kind(
        self,
        factory: sessionmaker[Session],
        owner_id: uuid.UUID,
        peer_id: uuid.UUID,
        *,
        kind: str,
        payload: dict[str, Any],
        msg_id: str,
        now: datetime,
        own_origin: str | None,
    ) -> str:
        """Seal ``payload`` as one ``kind`` envelope to an active peer of
        ``owner_id`` and POST it. Every caller has verified a signed
        approval first (a once approval, or a standing one checked for this
        use). Returns ``msg_id``; raises :class:`WriteError` otherwise."""
        with factory() as db:
            peer = db.get(FederationPeer, peer_id)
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
        wire = seal_envelope(
            kind=kind,
            payload=payload,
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
            raise WriteError(_refusal(response))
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


def _refusal(response: Any) -> str:
    """``peer_refused`` only for the peer inbox's own explicit refusal: a 400
    whose body is its JSON-RPC "refused" error (every inbox refusal looks
    the same on the wire, ADR 0034), so the peer doesn't have it.
    ``peer_unavailable`` for anything else: any other 4xx or 5xx, a 400
    from something else (a proxy), an oversized or unreadable answer, a rate
    limit. The peer may or may not have it. Shown to the owner (reviews of
    #548 and #550)."""
    if response.status_code != 400 or len(response.content) > MAX_ANSWER_BYTES:
        return "peer_unavailable"
    try:
        body = response.json()
    except ValueError:
        return "peer_unavailable"
    error = body.get("error") if isinstance(body, dict) else None
    if (
        isinstance(error, dict)
        and body.get("jsonrpc") == "2.0"
        and error.get("message") == "refused"
    ):
        return "peer_refused"
    return "peer_unavailable"


def _accepted(response: Any) -> bool:
    if response.status_code != 200 or len(response.content) > MAX_ANSWER_BYTES:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("result") == {"status": "accepted"}


# --- pairing, unpairing and rotation (Phase 10 slice 3) ------------------------


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _json_answer(response: Any) -> dict[str, Any]:
    if response.status_code != 200 or len(response.content) > MAX_ANSWER_BYTES:
        raise WriteError("peer_refused")
    try:
        body = response.json()
    except ValueError:
        raise WriteError("peer_refused") from None
    if not isinstance(body, dict):
        raise WriteError("peer_refused")
    return body


def _post(
    client_factory: Factory, host: str, path: str, raw: bytes, headers: dict[str, str]
) -> Any:
    try:
        with egress.sending_to([host]), client_factory() as client:
            return client.post(
                f"https://{host}{path}",
                content=raw,
                headers={"content-type": "application/json", **headers},
            )
    except egress.HTTPError as exc:
        raise WriteError(f"transport_{type(exc).__name__}"[:64]) from None


def _dumps(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def _send_envelope(
    client_factory: Factory,
    peer: FederationPeer,
    me: Identity,
    kind: str,
    payload: dict[str, Any],
    msg_id: str,
    now: datetime,
) -> None:
    their = PublicIdentity(peer.signing_public, peer.encryption_public)
    wire = seal_envelope(
        kind=kind,
        payload=payload,
        sender=me,
        sender_handle=peer.my_handle,
        recipient=their,
        recipient_handle=peer.their_handle,
        now=int(now.timestamp()),
        msg_id=msg_id,
    )
    host = urlsplit(peer.origin).hostname or ""
    response = _post(client_factory, host, INBOX_PATH, _dumps(_rpc(wire, msg_id)), {})
    if not _accepted(response):
        raise WriteError("peer_refused")


def pair(
    client_factory: Factory,
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    typed: FederationPair,
    now: datetime,
    own_origin: str | None,
) -> str:
    """Redeem an invite: commit, check the inviter's keys against the
    invite's fingerprint, reveal, and store the pending pairing with the
    number for the owner to read to the inviter's owner."""
    try:
        invite = parse_invite(typed.invite)
    except InviteError:
        raise WriteError("bad_invite") from None
    if own_origin is None:
        raise WriteError("federation_off")
    origin = f"https://{invite.host}"
    problem = peer_origin_problem(origin, own_origin)
    if problem is not None:
        raise WriteError(problem)
    with factory() as db, db.begin():
        me = ensure_identity(db, owner_id)
    key = invite_key(invite.secret)
    handle, n_b = new_handle(), new_nonce()
    public = me.public
    commit = _dumps(
        {
            "step": "commit",
            "lookup": invite.lookup,
            "handle": handle,
            "origin": check_origin(own_origin),
            "name": typed.name,
            "signing": _b64(public.signing),
            "encryption": _b64(public.encryption),
            "commit": _b64(commitment(n_b)),
        }
    )
    answer = _json_answer(
        _post(
            client_factory,
            invite.host,
            PAIR_PATH,
            commit,
            {"X-Pair-MAC": request_mac(key, commit)},
        )
    )
    try:
        theirs = PublicIdentity(
            base64.b64decode(answer["signing"], validate=True),
            base64.b64decode(answer["encryption"], validate=True),
        )
        their_handle = answer["handle"]
        n_a = base64.b64decode(answer["n_a"], validate=True)
    except (KeyError, TypeError, ValueError, IdentityError):
        raise WriteError("peer_refused") from None
    if compact_fingerprint(theirs.fingerprint) != invite.fingerprint:
        # Not the keys the invite named: someone in the middle, or a wrong
        # invite. Nothing more is sent.
        raise WriteError("fingerprint_mismatch")
    if not isinstance(their_handle, str) or len(their_handle) != 26 or len(n_a) != 32:
        raise WriteError("peer_refused")
    reveal = _dumps(
        {"step": "reveal", "lookup": invite.lookup, "handle": handle, "n_b": _b64(n_b)}
    )
    _json_answer(
        _post(
            client_factory,
            invite.host,
            PAIR_PATH,
            reveal,
            {"X-Pair-MAC": request_mac(key, reveal)},
        )
    )
    number = verification_number(
        key, invite.fingerprint, compact_fingerprint(public.fingerprint), n_a, n_b
    )
    with factory() as db, db.begin():
        peer = FederationPeer(
            owner_id=owner_id,
            my_handle=handle,
            their_handle=their_handle,
            origin=origin,
            display_name=None,
            signing_public=theirs.signing,
            encryption_public=theirs.encryption,
            fingerprint=theirs.fingerprint,
            level=typed.level,
            status="pending",
            role="redeemer",
            verification_number=number,
            expires_at=now + PENDING_TTL,
        )
        db.add(peer)
        db.flush()
        return str(peer.id)


def accept(
    client_factory: Factory,
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    approval_id: uuid.UUID,
    typed: FederationAccept,
    now: datetime,
) -> str:
    """Send ``pair_accept`` to the redeemer, then make the pairing active."""
    with factory() as db:
        peer = db.get(FederationPeer, typed.peer_id)
        if (
            peer is None
            or peer.owner_id != owner_id
            or peer.status != "pending"
            or peer.role != "inviter"
            or peer.n_b is None
            or peer.expires_at is None
            or peer.expires_at <= now
        ):
            raise WriteError("no_pairing")
        me = identity_for(db, owner_id)
        if me is None:
            raise WriteError("no_identity")
        db.expunge(peer)
    payload = {} if typed.name is None else {"name": typed.name}
    _send_envelope(
        client_factory, peer, me, "pair_accept", payload, approval_id.hex, now
    )
    with factory() as db, db.begin():
        row = db.get(FederationPeer, typed.peer_id, with_for_update=True)
        if row is None:
            raise WriteError("no_pairing")
        invite = db.get(FederationInvite, row.invite_id) if row.invite_id else None
        if invite is not None:
            invite.end()  # and its sealed key with it (review of #352)
        row.status = "active"
        row.level = typed.level
        row.n_a = row.b_commit = row.n_b = None
        row.expires_at = None
        row.number_attempts = 0
    return str(typed.peer_id)


def unpair_notice(
    client_factory: Factory,
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    approval_id: uuid.UUID,
    typed: FederationUnpairNotice,
    now: datetime,
) -> str:
    """Tell the peer, then unpair on this side (D10)."""
    with factory() as db:
        peer = db.get(FederationPeer, typed.peer_id)
        if peer is None or peer.owner_id != owner_id or peer.status != "active":
            raise WriteError("no_peer")
        me = identity_for(db, owner_id)
        if me is None:
            raise WriteError("no_identity")
        db.expunge(peer)
    _send_envelope(client_factory, peer, me, "unpaired", {}, approval_id.hex, now)
    with factory() as db, db.begin():
        db.execute(delete(FederationPeer).where(FederationPeer.id == typed.peer_id))
    return str(typed.peer_id)


def rotate(
    client_factory: Factory,
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    approval_id: uuid.UUID,
    now: datetime,
) -> str:
    """Send a hand-over signed by the old key to every active peer, then swap
    the keys. A peer that didn't get it keeps the old keys and refuses the new
    signatures: the owner sees ``sent:<ok>/<all>`` and can re-pair it. The
    keys are swapped even then: a rotation may be because the old key was
    exposed."""
    with factory() as db, db.begin():
        me = identity_for(db, owner_id)
        if me is None:
            raise WriteError("no_identity")
        if pending_pairings(db, owner_id):
            raise WriteError("pairings_pending")
        # Stored (sealed) before any peer is told: a retry reuses it.
        new = stage_next_identity(db, owner_id)
    with factory() as db:
        peers = list(
            db.scalars(
                select(FederationPeer).where(
                    FederationPeer.owner_id == owner_id,
                    FederationPeer.status == "active",
                )
            )
        )
        for p in peers:
            db.expunge(p)
    statement, signature = handover(me, new.public, now)
    payload = {"statement": _b64(statement), "signature": _b64(signature)}
    sent = 0
    for i, peer in enumerate(peers):
        msg_id = uuid.UUID(int=(approval_id.int + i) % (1 << 128)).hex
        try:
            _send_envelope(
                client_factory, peer, me, "key_rotation", payload, msg_id, now
            )
            sent += 1
        except Exception as exc:  # one peer's failure mustn't stop the swap
            logger.warning(
                "key rotation not delivered to a peer",
                extra={"error": type(exc).__name__},
            )
    with factory() as db, db.begin():
        replace_identity(db, owner_id, new)
    return f"sent:{sent}/{len(peers)}"
