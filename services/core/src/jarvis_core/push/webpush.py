"""Web Push message encryption (RFC 8291, aes128gcm) and VAPID (RFC 8292).

Built only from standard primitives in ``cryptography`` (ECDH P-256,
HKDF-SHA-256 via HMAC, AES-128-GCM, ECDSA P-256/SHA-256), so there is no
extra dependency. The RFC 8291 Appendix A test vector is in the tests.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

RECORD_SIZE = 4096
_CURVE = ec.SECP256R1()


class WebPushError(ValueError):
    """Malformed subscription keys or VAPID key."""


def b64u_decode(text: str) -> bytes:
    """Decode unpadded base64url."""
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as exc:
        raise WebPushError("invalid base64url") from exc


def b64u_encode(data: bytes) -> str:
    """Encode as unpadded base64url."""
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def _public_bytes(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def encrypt(
    plaintext: bytes,
    ua_public: bytes,
    auth_secret: bytes,
    *,
    as_private: ec.EllipticCurvePrivateKey | None = None,
    salt: bytes | None = None,
) -> bytes:
    """Encrypt ``plaintext`` for one subscription (RFC 8291, single record).

    ``as_private`` and ``salt`` are fresh random values unless given (tests).
    """
    if len(ua_public) != 65 or ua_public[0] != 0x04:
        raise WebPushError("p256dh must be an uncompressed P-256 point")
    if len(auth_secret) != 16:
        raise WebPushError("auth secret must be 16 bytes")
    if len(plaintext) > RECORD_SIZE - 17 - 86:
        raise WebPushError("payload too large")
    try:
        ua_key = ec.EllipticCurvePublicKey.from_encoded_point(_CURVE, ua_public)
    except ValueError as exc:
        raise WebPushError("p256dh is not a valid P-256 point") from exc

    as_private = as_private or ec.generate_private_key(_CURVE)
    salt = salt if salt is not None else os.urandom(16)
    as_public = _public_bytes(as_private.public_key())

    ecdh_secret = as_private.exchange(ec.ECDH(), ua_key)
    # RFC 8291 section 3.3/3.4: combine the ECDH secret with the auth secret.
    prk_key = _hmac(auth_secret, ecdh_secret)
    key_info = b"WebPush: info\x00" + ua_public + as_public
    ikm = _hmac(prk_key, key_info + b"\x01")
    # RFC 8188: derive the content-encryption key and nonce from the salt.
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]

    # One record: plaintext followed by the last-record delimiter 0x02.
    ciphertext = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    header = salt + struct.pack("!IB", RECORD_SIZE, len(as_public)) + as_public
    return header + ciphertext


class Vapid:
    """The application server's VAPID identity (RFC 8292)."""

    def __init__(self, private_key_b64u: str, subject: str) -> None:
        raw = b64u_decode(private_key_b64u)
        if len(raw) != 32:
            raise WebPushError("VAPID private key must be 32 bytes (base64url)")
        if not subject.startswith(("mailto:", "https://")):
            raise WebPushError("VAPID subject must be a mailto: or https:// URI")
        self._key = ec.derive_private_key(int.from_bytes(raw, "big"), _CURVE)
        self.subject = subject
        self.public_key = b64u_encode(_public_bytes(self._key.public_key()))

    @staticmethod
    def generate() -> str:
        """A new private key, base64url (store it as a secret)."""
        key = ec.generate_private_key(_CURVE)
        return b64u_encode(key.private_numbers().private_value.to_bytes(32, "big"))

    def authorization(self, endpoint: str, *, now: int | None = None) -> str:
        """The ``Authorization`` header value for a push to ``endpoint``."""
        parts = urlsplit(endpoint)
        claims = {
            # Origin without port or userinfo (endpoints are https on 443).
            "aud": f"https://{parts.hostname}",
            "exp": (now or int(time.time())) + 12 * 3600,
            "sub": self.subject,
        }
        header = {"typ": "JWT", "alg": "ES256"}
        signing_input = (
            b64u_encode(json.dumps(header, separators=(",", ":")).encode())
            + "."
            + b64u_encode(json.dumps(claims, separators=(",", ":")).encode())
        )
        der = self._key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        signature = b64u_encode(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
        return f"vapid t={signing_input}.{signature}, k={self.public_key}"
