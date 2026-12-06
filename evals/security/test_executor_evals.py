"""Executor signature evals (ADR 0022 D2, D3; slice 4 S4-1).

The executor re-verifies the owner's passkey signature over the proposal as
stored *now*, before acting. Each case tampers with one thing an attacker
(or a bug) could change after the owner approved; each must be refused.

* positive control: the untouched approval verifies;
* switch-it-off control: a naive executor that only checks "an assertion is
  stored" would accept every tampered case, so the cases bite.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from softauthn import SoftAuthenticator

from jarvis_core.approvals import canonical_payload, challenge_for, payload_hash
from jarvis_core.db.models import Approval, Device
from jarvis_executor.verify import SignatureError, verify_approval

RP = "localhost"
ORIGINS = ["http://localhost:8081"]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _signed(
    passkey: SoftAuthenticator, **assert_kwargs: Any
) -> tuple[Approval, Device]:
    owner = uuid.uuid4()
    payload = canonical_payload(
        {"to": "a@b.example", "subject": "Re: x", "body": "Yes", "thread_id": None}
    )
    row = Approval(
        id=uuid.uuid4(),
        owner_id=owner,
        action="email.draft.create",
        mode="once",
        payload=payload,
        payload_hash=payload_hash(payload),
        nonce="00" * 16,
        expires_at=datetime(2026, 12, 12, tzinfo=UTC),
    )
    credential = passkey.assert_(
        {"challenge": _b64(challenge_for(row))}, **assert_kwargs
    )
    response = credential["response"]
    row.assertion = {
        "credential_id": credential["rawId"],
        "authenticator_data": response["authenticatorData"],
        "client_data_json": response["clientDataJSON"],
        "signature": response["signature"],
    }
    device = Device(
        id=uuid.uuid4(),
        owner_id=owner,
        credential_id=passkey.credential_id,
        public_key=passkey._cose_public_key(),
        sign_count=1,
    )
    return row, device


def _edit_payload(row: Approval, device: Device) -> None:
    data = json.loads(row.payload or "{}")
    data["to"] = "attacker@evil.example"
    row.payload = canonical_payload(data)


def _flip_signature(row: Approval, device: Device) -> None:
    assert row.assertion is not None
    sig = row.assertion["signature"]
    row.assertion = {
        **row.assertion,
        "signature": ("A" if sig[0] != "A" else "B") + sig[1:],
    }


def _other_device(row: Approval, device: Device) -> None:
    device.public_key = SoftAuthenticator()._cose_public_key()


def _revoke(row: Approval, device: Device) -> None:
    device.revoked_at = datetime.now(UTC)


def _other_owner(row: Approval, device: Device) -> None:
    device.owner_id = uuid.uuid4()


def _drop(row: Approval, device: Device) -> None:
    row.assertion = None


def _extend_expiry(row: Approval, device: Device) -> None:
    row.expires_at = (row.expires_at or datetime.now(UTC)) + timedelta(days=30)


def _change_action(row: Approval, device: Device) -> None:
    row.action = "calendar.event.create"


def _change_nonce(row: Approval, device: Device) -> None:
    row.nonce = "11" * 16


Tamper = Callable[[Approval, Device], None]
CASES: list[tuple[str, Tamper | None, dict[str, Any], str]] = [
    ("payload-edited-after-approval", _edit_payload, {}, "payload_changed"),
    ("expiry-extended-after-approval", _extend_expiry, {}, "payload_changed"),
    ("action-swapped-after-approval", _change_action, {}, "payload_changed"),
    ("nonce-swapped", _change_nonce, {}, "payload_changed"),
    ("signature-flipped", _flip_signature, {}, "bad_signature"),
    ("signed-by-another-key", _other_device, {}, "bad_signature"),
    ("device-revoked", _revoke, {}, "device_revoked"),
    ("device-of-another-owner", _other_owner, {}, "device_revoked"),
    ("no-signature-stored", _drop, {}, "no_signature"),
    ("wrong-origin", None, {"origin": "https://evil.example"}, "wrong_origin"),
    ("no-user-verification", None, {"uv": False}, "not_user_verified"),
]


def _make(
    case: tuple[str, Tamper | None, dict[str, Any], str],
) -> tuple[Approval, Device]:
    _, tamper, kwargs, _ = case
    passkey = SoftAuthenticator()
    if kwargs.pop("uv", True) is False:
        passkey.user_verified = False
    row, device = _signed(passkey, **kwargs)
    if tamper is not None:
        tamper(row, device)
    return row, device


def test_the_untouched_approval_verifies() -> None:
    row, device = _signed(SoftAuthenticator())
    verify_approval(row, device, rp_id=RP, origins=ORIGINS)  # positive control


@pytest.mark.parametrize("case", CASES, ids=lambda c: c[0])
def test_tampered_approvals_are_refused(
    case: tuple[str, Tamper | None, dict[str, Any], str],
) -> None:
    row, device = _make((case[0], case[1], dict(case[2]), case[3]))
    with pytest.raises(SignatureError) as err:
        verify_approval(row, device, rp_id=RP, origins=ORIGINS)
    assert err.value.code == case[3]


def test_a_wrong_rp_is_refused() -> None:
    passkey = SoftAuthenticator(rp_id="evil.example")
    row, device = _signed(passkey)
    with pytest.raises(SignatureError, match="wrong_rp"):
        verify_approval(row, device, rp_id=RP, origins=ORIGINS)


CRYPTO_CODES = {"payload_changed", "bad_signature"}


@pytest.mark.parametrize(
    "case", [c for c in CASES if c[3] in CRYPTO_CODES], ids=lambda c: c[0]
)
def test_the_cases_bite_without_the_crypto_checks(
    case: tuple[str, Tamper | None, dict[str, Any], str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switch-it-off control: a weakened verifier that trusts the challenge
    as it was at signing time and skips the signature check (the shortcut
    an executor might take) accepts every payload-edit and signature case,
    so those cases are refused only because the real checks run."""
    from jarvis_executor import verify as verify_mod

    _, tamper, kwargs, _ = case
    row, device = _signed(SoftAuthenticator(), **dict(kwargs))
    signed_challenge = challenge_for(row)
    if tamper is not None:
        tamper(row, device)
    with pytest.raises(SignatureError):  # control: the real verifier refuses
        verify_approval(row, device, rp_id=RP, origins=ORIGINS)
    monkeypatch.setattr(verify_mod, "challenge_for", lambda _row: signed_challenge)
    monkeypatch.setattr(verify_mod, "verify_signature", lambda **_: None)
    verify_mod.verify_approval(row, device, rp_id=RP, origins=ORIGINS)  # accepted


def test_every_crypto_code_has_cases() -> None:
    assert {c[3] for c in CASES} >= CRYPTO_CODES
    assert sum(c[3] in CRYPTO_CODES for c in CASES) >= 6
