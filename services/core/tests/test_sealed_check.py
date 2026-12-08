"""The sealed-envelope check used by the sealing tests (#511)."""

from __future__ import annotations

import base64

from sealed_check import MIN_ENVELOPE_BYTES, is_envelope

from jarvis_guardian import crypto


def _token(blob: bytes) -> str:
    return "v1:" + base64.urlsafe_b64encode(blob).decode().rstrip("=")


def test_a_real_envelope_passes() -> None:
    ring = crypto.Keyring.from_env_value("k1:" + crypto.generate_key())
    assert is_envelope(crypto.encrypt(b"", ring, b"aad"))
    assert is_envelope(crypto.encrypt(b"Maya", ring, b"aad"))


def test_ciphertext_that_happens_to_spell_a_name_still_passes() -> None:
    """The old check (``"Maya" not in value``) failed on this by chance."""
    body = "AQFr" + "Maya" * 40  # version 1, kid length 1, then "random" bytes
    value = "v1:" + body
    assert "Maya" in value  # what made the old check flaky
    assert is_envelope(value)


def test_plaintext_and_broken_values_fail() -> None:
    for value in (
        "Maya",
        "v1:Maya",  # too short to be an envelope
        "v1:" + "Maya and Sam" * 20,  # spaces: not base64url
        _token(bytes([2]) + bytes(MIN_ENVELOPE_BYTES)),  # wrong version
        _token(bytes([1]) + bytes(MIN_ENVELOPE_BYTES - 2)),  # one byte short
        None,
    ):
        assert not is_envelope(value), value
