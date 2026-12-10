"""The tunnel between the laptop connector and the relay.

The connector dials the relay's tunnel port over TLS (the relay's own name and
certificate, never the laptop's) and opens two kinds of connection:

- one **control** connection per laptop, on which the relay says
  ``{"t": "open", "stream": <id>}`` when a client arrives;
- one **data** connection per client stream, which the relay then joins to
  the client's socket and copies bytes both ways.

Every connection starts the same way:

1. connector → relay: ``{"t": "hello", "v": 1, "role", "name", "stream"}``
2. relay → connector: ``{"t": "challenge", "nonce": <32 random bytes, hex>}``
3. connector → relay: ``{"t": "auth", "sig": <Ed25519 signature, hex>}`` over
   :func:`signed_bytes` (role, name, stream and the nonce)
4. relay → connector: ``{"t": "ok"}``, or it closes the connection.

The relay holds only the public key, so it can check a laptop but can't act
as one. A fresh nonce per connection makes a captured signature useless.

Frames are a 4-byte big-endian length and a JSON object, at most
:data:`MAX_FRAME` bytes. After ``ok`` a data connection carries raw bytes.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import struct
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

VERSION = 1
MAX_FRAME = 4096
NONCE_BYTES = 32
CONTEXT = b"jarvis-relay-v1"
# The laptop's Ed25519 private key, which signs each tunnel hello. An alias:
# a name for its role, not a second type.
Signer = Ed25519PrivateKey
Role = Literal["control", "data"]
STREAM_ID = re.compile(r"[0-9a-f]{32}\Z")


class ProtocolError(ValueError):
    """The peer broke the tunnel protocol; the connection is closed."""


async def read_frame(reader: asyncio.StreamReader) -> dict[str, Any]:
    """One JSON frame."""
    (length,) = struct.unpack(">I", await reader.readexactly(4))
    if not 0 < length <= MAX_FRAME:
        raise ProtocolError("frame size")
    try:
        value = json.loads(await reader.readexactly(length))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("frame is not JSON") from exc
    if not isinstance(value, dict) or not isinstance(value.get("t"), str):
        raise ProtocolError("frame is not a typed object")
    return value


def encode_frame(value: dict[str, Any]) -> bytes:
    """A frame's bytes."""
    data = json.dumps(value, separators=(",", ":")).encode()
    if len(data) > MAX_FRAME:
        raise ProtocolError("frame size")
    return struct.pack(">I", len(data)) + data


async def write_frame(writer: asyncio.StreamWriter, value: dict[str, Any]) -> None:
    """Send one frame."""
    writer.write(encode_frame(value))
    await writer.drain()


def _field(value: str) -> bytes:
    data = value.encode()
    return struct.pack(">H", len(data)) + data


def signed_bytes(role: Role, name: str, stream: str, nonce: bytes) -> bytes:
    """What the connector signs: each field length-prefixed, so no two
    different hellos can sign the same bytes."""
    if len(nonce) != NONCE_BYTES:
        raise ProtocolError("nonce size")
    return CONTEXT + _field(role) + _field(name) + _field(stream) + nonce


def sign(key: Signer, role: Role, name: str, stream: str, nonce: bytes) -> str:
    """The hex signature for an auth frame."""
    return key.sign(signed_bytes(role, name, stream, nonce)).hex()


def verify(
    key: Ed25519PublicKey, role: Role, name: str, stream: str, nonce: bytes, sig: str
) -> bool:
    """Whether ``sig`` is the laptop's signature over this hello and nonce."""
    try:
        key.verify(bytes.fromhex(sig), signed_bytes(role, name, stream, nonce))
    except (InvalidSignature, ValueError):
        return False
    return True


def public_key_text(key: Ed25519PublicKey) -> str:
    """The public key as the relay's config holds it: raw 32 bytes, base64url."""
    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def load_public_key(text: str) -> Ed25519PublicKey:
    """Parse :func:`public_key_text`."""
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if len(raw) != 32:  # Ed25519 public keys are 32 bytes
        raise ValueError("an Ed25519 public key is 32 bytes")
    return Ed25519PublicKey.from_public_bytes(raw)
