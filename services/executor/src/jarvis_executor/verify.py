"""Re-verify a stored approval signature before acting (ADR 0022 D3).

The approval ceremony already checked the assertion once (counter included).
Here the executor checks it again, independently, against the proposal as
stored *now*: client data type, challenge (recomputed from the current
payload), origin; authenticator data RP id hash and the user-present and
user-verified flags; and the signature with the device's public key. An
edited payload, a revoked device or a forged assertion all fail.
"""

from __future__ import annotations

import base64
import hashlib
import json

from webauthn.helpers import (
    decode_credential_public_key,
    decoded_public_key_to_cryptography,
    parse_authenticator_data,
    verify_signature,
)

from jarvis_core.approvals import ApprovalError, challenge_for
from jarvis_core.db.models import Approval, Device


class SignatureError(ValueError):
    """The stored approval signature doesn't hold. ``code`` says why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _unb64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError):
        raise SignatureError("malformed_assertion") from None


def verify_approval(
    row: Approval,
    device: Device | None,
    *,
    rp_id: str,
    origins: list[str],
) -> None:
    """Raise :class:`SignatureError` unless ``row`` carries a valid passkey
    signature, by a non-revoked device of the same owner, over the proposal
    exactly as stored now."""
    stored = row.assertion
    if not stored:
        raise SignatureError("no_signature")
    if device is None or device.owner_id != row.owner_id or device.revoked_at:
        raise SignatureError("device_revoked")
    if _unb64(stored.get("credential_id", "")) != device.credential_id:
        raise SignatureError("wrong_device")
    client_raw = _unb64(stored.get("client_data_json", ""))
    auth_raw = _unb64(stored.get("authenticator_data", ""))
    signature = _unb64(stored.get("signature", ""))
    try:
        client = json.loads(client_raw)
    except ValueError:
        raise SignatureError("malformed_assertion") from None
    if not isinstance(client, dict) or client.get("type") != "webauthn.get":
        raise SignatureError("wrong_type")
    try:
        challenge = challenge_for(row)
    except ApprovalError:
        raise SignatureError("bad_nonce") from None
    expected = base64.urlsafe_b64encode(challenge).decode().rstrip("=")
    if client.get("challenge") != expected:
        raise SignatureError("payload_changed")
    if client.get("origin") not in origins:
        raise SignatureError("wrong_origin")
    try:
        auth = parse_authenticator_data(auth_raw)
    except Exception:  # the library raises its own parse errors
        raise SignatureError("malformed_assertion") from None
    if auth.rp_id_hash != hashlib.sha256(rp_id.encode()).digest():
        raise SignatureError("wrong_rp")
    if not (auth.flags.up and auth.flags.uv):
        raise SignatureError("not_user_verified")
    try:
        decoded = decode_credential_public_key(device.public_key)
        verify_signature(
            public_key=decoded_public_key_to_cryptography(decoded),
            signature_alg=decoded.alg,
            signature=signature,
            data=auth_raw + hashlib.sha256(client_raw).digest(),
        )
    except Exception:
        raise SignatureError("bad_signature") from None
