"""Identity keys (ADR 0034 decision 1).

Each user who turns federation on has an Ed25519 signing key and an X25519
encryption key, made on the instance. The private parts never leave it: the
core stores them sealed (ADR 0009) and nothing here logs, prints or returns
them (``repr`` shows the fingerprint only).

The fingerprint is ``SHA-256("jarvis/fed/v1/key" || signing public key ||
encryption public key)``, shown as 32 base32 characters in groups of four.
Rotation is a hand-over statement signed by the old signing key; a peer
accepts a new key only through one.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

KEY_DOMAIN = b"jarvis/fed/v1/key"
HANDOVER_DOMAIN = b"jarvis/fed/v1/handover\x00"
KEY_BYTES = 32


class IdentityError(ValueError):
    """A key or a hand-over statement is malformed or doesn't verify."""


def _raw_public(key: Ed25519PublicKey | X25519PublicKey) -> bytes:
    return key.public_bytes(Encoding.Raw, PublicFormat.Raw)


def fingerprint(signing: bytes, encryption: bytes) -> str:
    """The fingerprint of a pair of public keys: 32 base32 characters (160
    bits of SHA-256) in groups of four, the form shown to owners."""
    digest = hashlib.sha256(KEY_DOMAIN + signing + encryption).digest()
    text = base64.b32encode(digest[:20]).decode()
    return " ".join(text[i : i + 4] for i in range(0, len(text), 4))


@dataclass(frozen=True)
class PublicIdentity:
    """A user's two public keys, as a peer stores them."""

    signing: bytes
    encryption: bytes

    def __post_init__(self) -> None:
        if len(self.signing) != KEY_BYTES or len(self.encryption) != KEY_BYTES:
            msg = "public keys are 32 bytes each"
            raise IdentityError(msg)
        # Both must parse; a malformed key is refused here, not at use.
        try:
            Ed25519PublicKey.from_public_bytes(self.signing)
            encryption = X25519PublicKey.from_public_bytes(self.encryption)
            # A low-order X25519 point (all zeros, ...) gives no shared
            # secret: a trial exchange refuses it now, not at send time.
            X25519PrivateKey.generate().exchange(encryption)
        except ValueError as exc:
            msg = "unusable public key"
            raise IdentityError(msg) from exc

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.signing, self.encryption)

    def verify(self, signature: bytes, data: bytes) -> bool:
        """Whether ``signature`` is this identity's Ed25519 signature of ``data``."""
        try:
            Ed25519PublicKey.from_public_bytes(self.signing).verify(signature, data)
        except InvalidSignature:
            return False
        return True

    def encryption_key(self) -> X25519PublicKey:
        return X25519PublicKey.from_public_bytes(self.encryption)


@dataclass(frozen=True)
class Identity:
    """A user's private identity. Built only from fresh keys or from the
    sealed raw bytes the core stores; never printed."""

    signing_private: bytes = field(repr=False)
    encryption_private: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if (
            len(self.signing_private) != KEY_BYTES
            or len(self.encryption_private) != KEY_BYTES
        ):
            msg = "private keys are 32 bytes each"
            raise IdentityError(msg)

    @classmethod
    def generate(cls) -> Identity:
        """A new identity, from the operating system's random source."""
        signing = Ed25519PrivateKey.generate()
        encryption = X25519PrivateKey.generate()
        raw = (Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        return cls(signing.private_bytes(*raw), encryption.private_bytes(*raw))

    def __repr__(self) -> str:
        return f"Identity(fingerprint={self.public.fingerprint!r})"

    @property
    def public(self) -> PublicIdentity:
        return PublicIdentity(
            _raw_public(self._signing_key().public_key()),
            _raw_public(self.decryption_key().public_key()),
        )

    def _signing_key(self) -> Ed25519PrivateKey:
        return Ed25519PrivateKey.from_private_bytes(self.signing_private)

    def decryption_key(self) -> X25519PrivateKey:
        return X25519PrivateKey.from_private_bytes(self.encryption_private)

    def sign(self, data: bytes) -> bytes:
        return self._signing_key().sign(data)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def handover(old: Identity, new: PublicIdentity, at: datetime) -> tuple[bytes, bytes]:
    """A rotation statement and the old key's signature of it.

    The statement names the old fingerprint, the new public keys and the
    time, as canonical JSON; the signature covers a domain tag and it."""
    statement = json.dumps(
        {
            "v": 1,
            "old": old.public.fingerprint,
            "new_signing": _b64(new.signing),
            "new_encryption": _b64(new.encryption),
            "at": at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return statement, old.sign(HANDOVER_DOMAIN + statement)


def verify_handover(
    old: PublicIdentity, statement: bytes, signature: bytes
) -> PublicIdentity:
    """The new keys named by a hand-over signed by ``old``; raises
    :class:`IdentityError` unless the signature, the old fingerprint and the
    statement's shape all check out."""
    if not old.verify(signature, HANDOVER_DOMAIN + statement):
        msg = "hand-over signature does not verify"
        raise IdentityError(msg)
    try:
        body = json.loads(statement)
        if (
            not isinstance(body, dict)
            or set(body) != {"v", "old", "new_signing", "new_encryption", "at"}
            or body["v"] != 1
            or body["old"] != old.fingerprint
        ):
            raise ValueError
        new = PublicIdentity(
            base64.b64decode(body["new_signing"], validate=True),
            base64.b64decode(body["new_encryption"], validate=True),
        )
    except (ValueError, TypeError) as exc:
        msg = "hand-over statement is malformed"
        raise IdentityError(msg) from exc
    if new == old:
        msg = "hand-over names the same keys"
        raise IdentityError(msg)
    return new
