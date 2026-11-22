"""Envelope encryption for tokens and sensitive fields (AES-256-GCM).

Each value is encrypted with a fresh random data key (DEK). The DEK is
wrapped (encrypted) with a key-encryption key (KEK) from the keyring, which
comes from the environment and never touches the database.

Token format (text, safe for a TEXT column)::

    v1:<base64url( header || wrap_nonce || wrapped_dek || data_nonce || ct )>
    header = 0x01 || len(kid) || kid

Associated data (``aad``) binds a ciphertext to its context, e.g.
``b"oauth_tokens:<owner_id>:refresh_token"``. Decrypting with different
``aad`` fails, so a ciphertext can't be copied to another row or owner.

Key rotation: add a new key first in ``JARVIS_ENCRYPTION_KEYS`` (it becomes
primary), keep old keys for decryption, run :func:`rewrap` over stored values,
then remove the old key. See docs/security/encryption.md.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import sys
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = 1
PREFIX = "v1:"
KEY_BYTES = 32
NONCE_BYTES = 12
TAG_BYTES = 16
_KID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_DEK_CONTEXT = b"jarvis/dek/v1"


class CryptoError(Exception):
    """Raised for any encryption or decryption failure (no detail leaked)."""


@dataclass(frozen=True)
class Keyring:
    """Key-encryption keys by id. ``primary`` encrypts; all ids decrypt."""

    keys: dict[str, bytes] = field(repr=False)
    primary: str

    def __post_init__(self) -> None:
        if not self.keys:
            raise CryptoError("keyring is empty")
        for kid, key in self.keys.items():
            if not _KID.match(kid):
                raise CryptoError("invalid key id")
            if len(key) != KEY_BYTES:
                raise CryptoError("keys must be 32 bytes")
        if self.primary not in self.keys:
            raise CryptoError("primary key id not in keyring")

    @classmethod
    def from_env_value(cls, value: str) -> Keyring:
        """Parse ``"kid:base64key,kid2:base64key"``; the first entry is primary."""
        keys: dict[str, bytes] = {}
        order: list[str] = []
        for raw in value.split(","):
            item = raw.strip()
            if not item:
                continue
            kid, sep, b64 = item.partition(":")
            if not sep:
                raise CryptoError("keyring entries must be kid:base64key")
            if kid in keys:
                raise CryptoError("duplicate key id")
            try:
                keys[kid] = base64.urlsafe_b64decode(_pad(b64))
            except (binascii.Error, ValueError) as exc:
                raise CryptoError("key is not valid base64") from exc
            order.append(kid)
        if not order:
            raise CryptoError("keyring is empty")
        return cls(keys=keys, primary=order[0])

    def __repr__(self) -> str:
        return f"Keyring(ids={sorted(self.keys)}, primary={self.primary!r})"


def generate_key() -> str:
    """Return a new random 32-byte key, base64url-encoded."""
    return base64.urlsafe_b64encode(os.urandom(KEY_BYTES)).decode().rstrip("=")


def encrypt(plaintext: bytes, keyring: Keyring, aad: bytes) -> str:
    """Encrypt ``plaintext`` bound to ``aad`` with the keyring's primary key."""
    dek = AESGCM.generate_key(bit_length=256)
    kid = keyring.primary.encode()
    header = bytes([VERSION, len(kid)]) + kid
    wrap_nonce = os.urandom(NONCE_BYTES)
    wrapped = AESGCM(keyring.keys[keyring.primary]).encrypt(
        wrap_nonce, dek, _DEK_CONTEXT + header + aad
    )
    data_nonce = os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(dek).encrypt(data_nonce, plaintext, header + aad)
    blob = header + wrap_nonce + wrapped + data_nonce + ciphertext
    return PREFIX + base64.urlsafe_b64encode(blob).decode().rstrip("=")


def decrypt(token: str, keyring: Keyring, aad: bytes) -> bytes:
    """Decrypt a token from :func:`encrypt`. Raises :class:`CryptoError`."""
    header, kid, wrap_nonce, wrapped, data_nonce, ciphertext = _parse(token)
    key = keyring.keys.get(kid)
    if key is None:
        raise CryptoError("decryption failed")
    try:
        dek = AESGCM(key).decrypt(wrap_nonce, wrapped, _DEK_CONTEXT + header + aad)
        return AESGCM(dek).decrypt(data_nonce, ciphertext, header + aad)
    except InvalidTag as exc:
        raise CryptoError("decryption failed") from exc


def rewrap(token: str, keyring: Keyring, aad: bytes) -> str:
    """Re-encrypt under the current primary key (for rotation)."""
    return encrypt(decrypt(token, keyring, aad), keyring, aad)


def key_id(token: str) -> str:
    """Return the id of the key that wrapped ``token`` (for rotation jobs)."""
    return _parse(token)[1]


def _parse(token: str) -> tuple[bytes, str, bytes, bytes, bytes, bytes]:
    if not token.startswith(PREFIX):
        raise CryptoError("decryption failed")
    try:
        blob = base64.urlsafe_b64decode(_pad(token.removeprefix(PREFIX)))
    except (binascii.Error, ValueError) as exc:
        raise CryptoError("decryption failed") from exc
    if len(blob) < 2 or blob[0] != VERSION:
        raise CryptoError("decryption failed")
    kid_len = blob[1]
    header_len = 2 + kid_len
    min_len = header_len + NONCE_BYTES + KEY_BYTES + TAG_BYTES + NONCE_BYTES + TAG_BYTES
    if len(blob) < min_len:
        raise CryptoError("decryption failed")
    header = blob[:header_len]
    try:
        kid = header[2:].decode("ascii")
    except UnicodeDecodeError as exc:
        raise CryptoError("decryption failed") from exc
    pos = header_len
    wrap_nonce = blob[pos : pos + NONCE_BYTES]
    pos += NONCE_BYTES
    wrapped = blob[pos : pos + KEY_BYTES + TAG_BYTES]
    pos += KEY_BYTES + TAG_BYTES
    data_nonce = blob[pos : pos + NONCE_BYTES]
    pos += NONCE_BYTES
    return header, kid, wrap_nonce, wrapped, data_nonce, blob[pos:]


def _pad(b64: str) -> str:
    return b64 + "=" * (-len(b64) % 4)


if __name__ == "__main__":
    # python -m jarvis_guardian.crypto generate  -> prints a new key
    if sys.argv[1:] == ["generate"]:
        print(generate_key())
    else:
        sys.exit("usage: python -m jarvis_guardian.crypto generate")
