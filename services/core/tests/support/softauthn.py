"""A software WebAuthn authenticator for tests (P-256, "none" attestation).

Produces registration and assertion responses in the JSON shape browsers send
(``PublicKeyCredential.toJSON()``), so the server's verification path runs
exactly as in production.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import time
from dataclasses import dataclass, field
from typing import Any

import httpx2 as httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from webauthn.helpers import encode_cbor

BOOTSTRAP_TOKEN = "test-bootstrap-token-0123456789"  # noqa: S105  # test-only

FLAG_UP = 0x01
FLAG_UV = 0x04
FLAG_AT = 0x40


def b64url(data: bytes) -> str:
    """base64url without padding."""
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def b64url_decode(value: str) -> bytes:
    """Decode base64url with or without padding."""
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


@dataclass
class SoftAuthenticator:
    """One passkey on one simulated device."""

    rp_id: str = "localhost"
    origin: str = "http://localhost:8081"
    user_verified: bool = True
    credential_id: bytes = field(default_factory=lambda: os.urandom(32))
    key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1())
    )
    sign_count: int = 0

    def _rp_hash(self) -> bytes:
        return hashlib.sha256(self.rp_id.encode()).digest()

    def _flags(self, extra: int = 0) -> int:
        return FLAG_UP | (FLAG_UV if self.user_verified else 0) | extra

    def _cose_public_key(self) -> bytes:
        numbers = self.key.public_key().public_numbers()
        return encode_cbor(
            {
                1: 2,  # kty: EC2
                3: -7,  # alg: ES256
                -1: 1,  # crv: P-256
                -2: numbers.x.to_bytes(32, "big"),
                -3: numbers.y.to_bytes(32, "big"),
            }
        )

    def _client_data(self, kind: str, challenge: str, origin: str | None) -> bytes:
        return json.dumps(
            {
                "type": kind,
                "challenge": challenge,
                "origin": origin or self.origin,
                "crossOrigin": False,
            },
            separators=(",", ":"),
        ).encode()

    def register(
        self, options: dict[str, Any], *, origin: str | None = None
    ) -> dict[str, Any]:
        """Answer ``navigator.credentials.create`` options."""
        attested = (
            bytes(16)  # aaguid
            + struct.pack(">H", len(self.credential_id))
            + self.credential_id
            + self._cose_public_key()
        )
        auth_data = (
            self._rp_hash()
            + bytes([self._flags(FLAG_AT)])
            + struct.pack(">I", self.sign_count)
            + attested
        )
        attestation = encode_cbor({"fmt": "none", "attStmt": {}, "authData": auth_data})
        client_data = self._client_data("webauthn.create", options["challenge"], origin)
        return {
            "id": b64url(self.credential_id),
            "rawId": b64url(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64url(client_data),
                "attestationObject": b64url(attestation),
                "transports": ["internal"],
            },
            "clientExtensionResults": {},
            "authenticatorAttachment": "platform",
        }

    def assert_(
        self,
        options: dict[str, Any],
        *,
        origin: str | None = None,
        bump: int = 1,
        tamper_signature: bool = False,
    ) -> dict[str, Any]:
        """Answer ``navigator.credentials.get`` options."""
        self.sign_count += bump
        auth_data = (
            self._rp_hash()
            + bytes([self._flags()])
            + struct.pack(">I", self.sign_count)
        )
        client_data = self._client_data("webauthn.get", options["challenge"], origin)
        signed = auth_data + hashlib.sha256(client_data).digest()
        signature = self.key.sign(signed, ec.ECDSA(hashes.SHA256()))
        if tamper_signature:
            signature = signature[:-1] + bytes([signature[-1] ^ 0x01])
        return {
            "id": b64url(self.credential_id),
            "rawId": b64url(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64url(client_data),
                "authenticatorData": b64url(auth_data),
                "signature": b64url(signature),
                "userHandle": None,
            },
            "clientExtensionResults": {},
            "authenticatorAttachment": "platform",
        }


# --- DPoP-style proofs (#17, ADR 0016) ---------------------------------------


@dataclass
class ClientKey:
    """The app's session key (a P-256 key; WebCrypto in the real app)."""

    key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1())
    )

    @property
    def jwk(self) -> dict[str, str]:
        n = self.key.public_key().public_numbers()
        return {
            "kty": "EC",
            "crv": "P-256",
            "x": b64url(n.x.to_bytes(32, "big")),
            "y": b64url(n.y.to_bytes(32, "big")),
        }

    @property
    def jkt(self) -> str:
        """RFC 7638 thumbprint."""
        canonical = json.dumps(dict(sorted(self.jwk.items())), separators=(",", ":"))
        return b64url(hashlib.sha256(canonical.encode()).digest())

    def proof(
        self,
        method: str,
        url: str,
        token: str | None = None,
        *,
        iat: int | None = None,
        jti: str | None = None,
        header: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> str:
        """A signed proof for ``method`` ``url`` (query and fragment dropped)."""
        htu = url.split("?", 1)[0].split("#", 1)[0]
        claims: dict[str, Any] = {
            "jti": jti or b64url(os.urandom(16)),
            "htm": method.upper(),
            "htu": htu,
            "iat": int(time.time()) if iat is None else iat,
        }
        if token is not None:
            claims["ath"] = b64url(hashlib.sha256(token.encode()).digest())
        claims.update(extra or {})
        head = header or {"typ": "dpop+jwt", "alg": "ES256", "jwk": self.jwk}
        signing_input = (
            b64url(json.dumps(head, separators=(",", ":")).encode())
            + "."
            + b64url(json.dumps(claims, separators=(",", ":")).encode())
        )
        der = self.key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return (
            signing_input + "." + b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
        )


# Session token -> the key it is bound to (filled when a test client signs in
# or a test issues a session directly).
KEYS: dict[str, ClientKey] = {}
SESSION_PATHS = ("/auth/register/verify", "/auth/login/verify", "/auth/recover/verify")


def issue_session(db: Any, settings: Any, device: Any) -> Any:
    """``_issue_session`` with a fresh client key, remembered for the token."""
    from jarvis_core.auth.service import _issue_session

    key = ClientKey()
    issued = _issue_session(db, settings, device, jkt=key.jkt)
    KEYS[issued.token] = key
    return issued


class DPoPAuth(httpx.Auth):
    """Signs every request like the app does: a proof by the key bound to the
    request's session token, or a new key on the routes that create a session
    (the returned token is then bound to it). A request that already has a
    ``DPoP`` header is sent as it is."""

    requires_response_body = True

    def auth_flow(self, request: httpx.Request) -> Any:
        if "dpop" in request.headers:
            yield request
            return
        url = str(request.url)
        _, _, token = request.headers.get("authorization", "").partition(" ")
        token = token.strip()
        if token and token in KEYS:
            request.headers["dpop"] = KEYS[token].proof(request.method, url, token)
            yield request
            return
        if request.url.path in SESSION_PATHS:
            key = ClientKey()
            request.headers["dpop"] = key.proof(request.method, url)
            response = yield request
            if response.status_code == 200:
                KEYS[response.json()["token"]] = key
            return
        yield request
