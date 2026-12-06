"""The end-to-end envelope, version 1 (ADR 0034 decision 2).

Every message between assistants is one envelope:

* **Header**: canonical JSON (sorted keys, no spaces, ASCII) with exactly
  ``v`` (1), ``kind`` (a closed list), ``msg_id`` (128 random bits, hex),
  ``sent_at`` (Unix seconds), ``from`` and ``to`` (per-pairing handles). No
  fingerprints: they are the same in every pairing and would let the
  transport link one user's pairings.
* **Ciphertext**: HPKE base mode (RFC 9180: X25519, HKDF-SHA256,
  ChaCha20-Poly1305) to the recipient's encryption key, with the domain tag
  and the header bytes as ``info``, so a ciphertext can't be moved under
  another header. The pinned ``cryptography`` library does the HPKE.
* **Signature**: Ed25519 by the sender over a domain tag, then the header and
  the ciphertext, each length-prefixed. Checked over the exact bytes
  received, never a re-serialisation.

Wire form: ``MAGIC``, then the header, the ciphertext and the signature,
each with a 4-byte big-endian length. The transport carries it as base64.

The receiver's order (:func:`open_envelope`): size cap, framing, a strictly
canonical header, a known kind, a paired sender for this recipient, a kind
that sender may use, the time window, the signature, decryption, a JSON
object payload, then replay. Anything that fails raises :class:`Refused`
with a fixed code; nothing about the refused envelope is kept.
"""

from __future__ import annotations

import base64
import json
import re
import secrets
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from cryptography.hazmat.primitives import hpke

from jarvis_federation.keys import Identity, PublicIdentity

VERSION = 1
MAGIC = b"JFE1"
MAX_ENVELOPE_BYTES = 64 * 1024
MAX_PAYLOAD_BYTES = 32 * 1024
# A well-formed header is about 150 bytes; anything far larger is refused
# before it is parsed.
MAX_HEADER_BYTES = 512
# A message more than this far from the receiver's clock is refused.
WINDOW_SECONDS = 10 * 60
# Seen ids are kept until sent_at plus this, which covers the whole window
# (sent_at + 10 minutes) with a margin, so no id that could still pass the
# time check is forgotten.
SEEN_SECONDS = 12 * 60
SIGNATURE_BYTES = 64

SIG_DOMAIN = b"jarvis/fed/v1/sig\x00"
HPKE_INFO = b"jarvis/fed/v1/hpke\x00"

# The closed list of kinds (phase doc slices 3-4). A peer's level narrows it.
KINDS: frozenset[str] = frozenset(
    {
        "pair_accept",
        "message",
        "freebusy_query",
        "freebusy_answer",
        "meeting_request",
        "meeting_reply",
        "list_change",
        "unpaired",
        "key_rotation",
    }
)

_HANDLE = re.compile(r"[a-z2-7]{26}")  # 128 bits, base32 lower case
_MSG_ID = re.compile(r"[0-9a-f]{32}")
_SUITE = hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.CHACHA20_POLY1305)
# A throwaway identity for the equal-work check above.
_DUMMY_PEER = Identity.generate().public


class Refused(Exception):  # noqa: N818  (a refusal, not an error)
    """An envelope was refused. ``code`` is one of a fixed set; it carries
    nothing from the envelope itself.

    The codes are for the receiver's own log and audit. Several are decided
    before the signature is checked (``not_for_me``, ``unknown_peer``,
    ``kind_not_allowed``, ``bad_time``), so returning them to the network
    would tell anyone holding an old envelope whether a pairing still exists.
    The inbox (slice 2) answers every refusal with one generic error."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Header:
    """The parsed header of an envelope."""

    kind: str
    msg_id: str
    sent_at: int
    sender: str  # the "from" handle
    recipient: str  # the "to" handle

    def to_bytes(self) -> bytes:
        return _canonical(
            {
                "v": VERSION,
                "kind": self.kind,
                "msg_id": self.msg_id,
                "sent_at": self.sent_at,
                "from": self.sender,
                "to": self.recipient,
            }
        )


@dataclass(frozen=True)
class Peer:
    """What the receiver knows about a paired sender: its keys and the
    kinds its level allows."""

    public: PublicIdentity
    kinds: frozenset[str]


@dataclass(frozen=True)
class Recipient:
    """The addressed user on this instance: their identity and their own
    replay guard (seen ids are kept per owner)."""

    identity: Identity
    replay: ReplayGuard


@dataclass(frozen=True)
class Opened:
    """A verified, decrypted envelope."""

    header: Header
    payload: dict[str, Any]


class ReplayGuard(Protocol):
    """Remembers message ids per sender handle until they expire."""

    def remember(self, sender: str, msg_id: str, expires_at: int) -> bool:
        """Record ``msg_id`` from ``sender``; False if it was already seen."""
        ...


class MemoryReplayGuard:
    """A :class:`ReplayGuard` in memory (tests, and the eval harness)."""

    def __init__(self) -> None:
        self._seen: dict[tuple[str, str], int] = {}

    def remember(self, sender: str, msg_id: str, expires_at: int) -> bool:
        key = (sender, msg_id)
        if key in self._seen:
            return False
        self._seen[key] = expires_at
        return True

    def purge(self, now: int) -> None:
        self._seen = {k: v for k, v in self._seen.items() if v > now}


def new_handle() -> str:
    """A fresh per-pairing handle: 128 random bits, base32 lower case."""

    return base64.b32encode(secrets.token_bytes(16)).decode().rstrip("=").lower()


def new_msg_id() -> str:
    return secrets.token_hex(16)


def _canonical(obj: dict[str, Any]) -> bytes:
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode()


def _no_constants(name: str) -> Any:
    """NaN and Infinity aren't JSON: refuse them on the way in too."""
    raise ValueError(name)


def _loads(raw: bytes) -> Any:
    """Strict JSON: no duplicate keys, no NaN or Infinity, and nesting so
    deep it would exhaust the parser's stack is refused, not raised."""
    try:
        return json.loads(
            raw, object_pairs_hook=_no_duplicates, parse_constant=_no_constants
        )
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise Refused("malformed") from None


def _lp(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _signed(header: bytes, ciphertext: bytes) -> bytes:
    return SIG_DOMAIN + _lp(header) + _lp(ciphertext)


def seal_envelope(
    *,
    kind: str,
    payload: dict[str, Any],
    sender: Identity,
    sender_handle: str,
    recipient: PublicIdentity,
    recipient_handle: str,
    now: int,
    msg_id: str | None = None,
) -> bytes:
    """Encrypt and sign ``payload`` for ``recipient``. Raises ValueError on
    a kind, handle or payload the receiver would refuse."""
    if kind not in KINDS:
        msg = "unknown kind"
        raise ValueError(msg)
    if not (_HANDLE.fullmatch(sender_handle) and _HANDLE.fullmatch(recipient_handle)):
        msg = "malformed handle"
        raise ValueError(msg)
    header = Header(
        kind, msg_id or new_msg_id(), now, sender_handle, recipient_handle
    ).to_bytes()
    body = _canonical(payload)
    if len(body) > MAX_PAYLOAD_BYTES:
        msg = "payload too large"
        raise ValueError(msg)
    ciphertext = _SUITE.encrypt(
        body, recipient.encryption_key(), info=HPKE_INFO + header
    )
    signature = sender.sign(_signed(header, ciphertext))
    wire = MAGIC + _lp(header) + _lp(ciphertext) + _lp(signature)
    if len(wire) > MAX_ENVELOPE_BYTES:
        msg = "envelope too large"
        raise ValueError(msg)
    return wire


def _split(wire: bytes) -> tuple[bytes, bytes, bytes]:
    if not wire.startswith(MAGIC):
        raise Refused("malformed")
    parts: list[bytes] = []
    pos = len(MAGIC)
    for _ in range(3):
        if pos + 4 > len(wire):
            raise Refused("malformed")
        (size,) = struct.unpack(">I", wire[pos : pos + 4])
        pos += 4
        if size > len(wire) - pos:
            raise Refused("malformed")
        parts.append(wire[pos : pos + size])
        pos += size
    if pos != len(wire):
        raise Refused("malformed")
    return parts[0], parts[1], parts[2]


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise Refused("malformed")
        out[key] = value
    return out


def parse_header(raw: bytes) -> Header:
    """A header, only if ``raw`` is exactly its canonical form."""
    # Size and first byte before any parsing: a deeply nested array can't
    # reach the JSON parser.
    if len(raw) > MAX_HEADER_BYTES or not raw.startswith(b'{"'):
        raise Refused("malformed")
    obj = _loads(raw)
    if (
        not isinstance(obj, dict)
        or set(obj) != {"v", "kind", "msg_id", "sent_at", "from", "to"}
        or obj["v"] != VERSION
        or type(obj["v"]) is not int
        or not isinstance(obj["kind"], str)
        or not isinstance(obj["msg_id"], str)
        or not _MSG_ID.fullmatch(obj["msg_id"])
        or type(obj["sent_at"]) is not int
        or not isinstance(obj["from"], str)
        or not isinstance(obj["to"], str)
        or not _HANDLE.fullmatch(obj["from"])
        or not _HANDLE.fullmatch(obj["to"])
    ):
        raise Refused("malformed")
    header = Header(obj["kind"], obj["msg_id"], obj["sent_at"], obj["from"], obj["to"])
    if header.to_bytes() != raw:
        raise Refused("malformed")  # one encoding only
    return header


def open_envelope(
    wire: bytes,
    *,
    recipient: Callable[[str], Recipient | None],
    peer: Callable[[str, str], Peer | None],
    now: int,
) -> Opened:
    """Verify and decrypt ``wire``.

    ``recipient(to_handle)`` gives the addressed user's identity and their
    replay guard, or None. ``peer(to_handle, from_handle)`` gives that
    user's paired peer, or None. Raises :class:`Refused` on anything else.

    The replay check comes right after the signature and before decryption,
    so a captured envelope sent again costs one signature check only."""
    if len(wire) > MAX_ENVELOPE_BYTES:
        raise Refused("too_large")
    raw_header, ciphertext, signature = _split(wire)
    header = parse_header(raw_header)
    if header.kind not in KINDS:
        raise Refused("unknown_kind")
    # The time first: it costs nothing and says nothing about pairings.
    if abs(now - header.sent_at) > WINDOW_SECONDS:
        raise Refused("bad_time")
    me = recipient(header.recipient)
    sender = peer(header.recipient, header.sender) if me is not None else None
    if me is None or sender is None or header.kind not in sender.kinds:
        # A signature check all the same (with a throwaway key), so a paired
        # and an unknown handle cost the same work (ADR 0034 section 2).
        _DUMMY_PEER.verify(signature, _signed(raw_header, ciphertext))
        if me is None:
            raise Refused("not_for_me")
        raise Refused("unknown_peer" if sender is None else "kind_not_allowed")
    if len(signature) != SIGNATURE_BYTES or not sender.public.verify(
        signature, _signed(raw_header, ciphertext)
    ):
        raise Refused("bad_signature")
    if not me.replay.remember(
        header.sender, header.msg_id, header.sent_at + SEEN_SECONDS
    ):
        raise Refused("replay")
    try:
        body = _SUITE.decrypt(
            ciphertext, me.identity.decryption_key(), info=HPKE_INFO + raw_header
        )
    except Exception:  # InvalidTag, or a malformed encapsulated key
        raise Refused("undecryptable") from None
    if len(body) > MAX_PAYLOAD_BYTES or not body.startswith(b"{"):
        raise Refused("bad_payload")
    try:
        payload = _loads(body)
    except Refused:
        raise Refused("bad_payload") from None
    if not isinstance(payload, dict):
        raise Refused("bad_payload")
    return Opened(header, payload)
