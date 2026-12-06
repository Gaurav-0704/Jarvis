"""DPoP-style proof of possession for sessions (#17, RFC 9449, ADR 0016).

The app holds a non-extractable P-256 key (WebCrypto, kept in IndexedDB).
When a session is created (bootstrap, login, recovery) the request carries
a proof signed with that key, and the session is bound to the key's RFC 7638
thumbprint (``jkt``). Every authenticated request then carries a fresh proof:

* header ``{"typ": "dpop+jwt", "alg": "ES256", "jwk": <public P-256 key>}``;
* claims ``htm`` (the HTTP method), ``htu`` (the URL without query or
  fragment), ``iat`` (seconds; within a short window), ``jti`` (unique; the
  caller records it so a proof works once) and, with a session token,
  ``ath`` (base64url SHA-256 of the token).

This module only checks a proof's shape, signature and claims. Binding and
replay records are the caller's job (``auth.service`` and ``auth.deps``).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

HEADER = "dpop"
SCHEME = "DPoP"
# A proof is accepted from MAX_AGE seconds before now to MAX_SKEW after
# (client clocks drift a little). Its jti is remembered for longer than that.
MAX_AGE_SECONDS = 60
MAX_SKEW_SECONDS = 30
JTI_TTL_SECONDS = MAX_AGE_SECONDS + MAX_SKEW_SECONDS + 30
MAX_PROOF_CHARS = 2048
_JTI_MIN, _JTI_MAX = 16, 128
_TYP = "dpop+jwt"
_ALG = "ES256"
_JWK_KEYS = {"kty", "crv", "x", "y"}


class ProofError(ValueError):
    """The proof is missing, malformed, stale or doesn't match the request.
    The message is for logs and tests; clients only ever see a 401."""


@dataclass(frozen=True)
class Proof:
    """A proof that passed every check."""

    jkt: str
    jti: str
    iat: int


class ProofClockError(ProofError):
    """The proof passed every check except its time: the device clock is
    off (#113). Raised only after the signature and every other claim
    check out, so it says nothing about a forged or mismatched proof."""

    def __init__(self, proof: Proof) -> None:
        super().__init__("proof is too old or from the future")
        self.proof = proof


def b64url(data: bytes) -> str:
    """base64url without padding."""
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    if not value or any(c in value for c in "+/="):
        raise ProofError("not base64url")
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ProofError("not base64url") from exc


def _json_part(value: str) -> dict[str, Any]:
    try:
        data = json.loads(_b64url_decode(value))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProofError("not JSON") from exc
    if not isinstance(data, dict):
        raise ProofError("not a JSON object")
    return data


def thumbprint(jwk: dict[str, Any]) -> str:
    """RFC 7638 thumbprint of a public P-256 JWK (base64url SHA-256)."""
    canonical = json.dumps(
        {"crv": jwk["crv"], "kty": jwk["kty"], "x": jwk["x"], "y": jwk["y"]},
        separators=(",", ":"),
        sort_keys=True,
    )
    return b64url(hashlib.sha256(canonical.encode("ascii")).digest())


def token_hash(token: str) -> str:
    """The ``ath`` claim for a session token."""
    return b64url(hashlib.sha256(token.encode("ascii")).digest())


def _public_key(jwk: object) -> tuple[ec.EllipticCurvePublicKey, dict[str, Any]]:
    # Only the four public members: a private "d", or anything else, is refused.
    if not isinstance(jwk, dict) or set(jwk) != _JWK_KEYS:
        raise ProofError("jwk must be a public P-256 key")
    if jwk["kty"] != "EC" or jwk["crv"] != "P-256":
        raise ProofError("jwk must be a public P-256 key")
    if not isinstance(jwk["x"], str) or not isinstance(jwk["y"], str):
        raise ProofError("jwk coordinates must be strings")
    x, y = _b64url_decode(jwk["x"]), _b64url_decode(jwk["y"])
    if len(x) != 32 or len(y) != 32:
        raise ProofError("jwk coordinates must be 32 bytes")
    try:
        key = ec.EllipticCurvePublicNumbers(
            int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()
        ).public_key()
    except ValueError as exc:  # not a point on the curve
        raise ProofError("jwk is not a valid P-256 point") from exc
    return key, jwk


def _same_url(htu: object, url: str) -> bool:
    if not isinstance(htu, str) or len(htu) > MAX_PROOF_CHARS:
        return False
    a, b = urlsplit(htu), urlsplit(url)
    return (a.scheme.lower(), a.netloc.lower(), a.path) == (
        b.scheme.lower(),
        b.netloc.lower(),
        b.path,
    ) and not (a.query or a.fragment)


def verify(
    proof: str | None,
    *,
    method: str,
    urls: tuple[str, ...],
    now: datetime,
    access_token: str | None = None,
) -> Proof:
    """Check one proof for this request.

    ``urls`` are the URLs this request may be known by (the public origin
    the app uses, and the URL the server saw); ``htu`` must equal one of
    them, ignoring query and fragment. With ``access_token``, ``ath`` must
    be its hash. Raises :class:`ProofError` on any failure.
    """
    if not proof or len(proof) > MAX_PROOF_CHARS:
        raise ProofError("missing or oversized proof")
    parts = proof.split(".")
    if len(parts) != 3:
        raise ProofError("not a compact JWS")
    header, claims = _json_part(parts[0]), _json_part(parts[1])
    if header.get("typ") != _TYP or header.get("alg") != _ALG:
        raise ProofError("wrong typ or alg")
    if set(header) != {"typ", "alg", "jwk"}:
        raise ProofError("unexpected header members")
    key, jwk = _public_key(header["jwk"])
    signature = _b64url_decode(parts[2])
    if len(signature) != 64:
        raise ProofError("signature must be raw r||s")
    der = encode_dss_signature(
        int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    )
    try:
        key.verify(
            der, f"{parts[0]}.{parts[1]}".encode("ascii"), ec.ECDSA(hashes.SHA256())
        )
    except InvalidSignature as exc:
        raise ProofError("bad signature") from exc
    if claims.get("htm") != method.upper():
        raise ProofError("htm does not match the request method")
    if not any(_same_url(claims.get("htu"), u) for u in urls):
        raise ProofError("htu does not match the request URL")
    iat = claims.get("iat")
    if not isinstance(iat, int) or isinstance(iat, bool):
        raise ProofError("iat must be an integer")
    age = now.timestamp() - iat
    # The time is checked last (below), so a clock error is told apart
    # only for a proof that is right in every other way (#113).
    off_clock = age > MAX_AGE_SECONDS or age < -MAX_SKEW_SECONDS
    jti = claims.get("jti")
    if not isinstance(jti, str) or not _JTI_MIN <= len(jti) <= _JTI_MAX:
        raise ProofError("jti must be a 16-128 character string")
    if access_token is not None:
        if claims.get("ath") != token_hash(access_token):
            raise ProofError("ath does not match the session token")
    elif "ath" in claims:
        raise ProofError("ath on a request without a session token")
    checked = Proof(jkt=thumbprint(jwk), jti=jti, iat=iat)
    if off_clock:
        raise ProofClockError(checked)
    return checked


def jti_hash(jti: str) -> bytes:
    """What the replay record stores (a fixed-size hash, not the jti)."""
    return hashlib.sha256(jti.encode("utf-8")).digest()
