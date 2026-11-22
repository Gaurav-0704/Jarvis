"""Envelope encryption tests (issue #7)."""

from __future__ import annotations

import base64

import pytest

from jarvis_guardian.crypto import (
    CryptoError,
    Keyring,
    decrypt,
    encrypt,
    generate_key,
    key_id,
    rewrap,
)

AAD = b"oauth_tokens:owner-1:refresh_token"


def _ring(*kids: str) -> Keyring:
    return Keyring.from_env_value(",".join(f"{k}:{generate_key()}" for k in kids))


def test_round_trip() -> None:
    ring = _ring("k1")
    token = encrypt(b"refresh-token-value", ring, AAD)
    assert token.startswith("v1:")
    assert decrypt(token, ring, AAD) == b"refresh-token-value"


def test_plaintext_not_visible_in_token() -> None:
    token = encrypt(b"refresh-token-value", _ring("k1"), AAD)
    raw = base64.urlsafe_b64decode(token[3:] + "==")
    assert b"refresh-token-value" not in raw


def test_each_encryption_is_unique() -> None:
    ring = _ring("k1")
    assert encrypt(b"same", ring, AAD) != encrypt(b"same", ring, AAD)


def test_empty_plaintext() -> None:
    ring = _ring("k1")
    assert decrypt(encrypt(b"", ring, AAD), ring, AAD) == b""


def test_wrong_key_fails() -> None:
    token = encrypt(b"secret", _ring("k1"), AAD)
    with pytest.raises(CryptoError):
        decrypt(token, _ring("k1"), AAD)


def test_unknown_key_id_fails() -> None:
    token = encrypt(b"secret", _ring("k1"), AAD)
    with pytest.raises(CryptoError):
        decrypt(token, _ring("k2"), AAD)


def test_wrong_aad_fails() -> None:
    ring = _ring("k1")
    token = encrypt(b"secret", ring, AAD)
    with pytest.raises(CryptoError):
        decrypt(token, ring, b"oauth_tokens:owner-2:refresh_token")


@pytest.mark.parametrize("position", [2, 5, 20, 60, -1])
def test_tampered_ciphertext_fails(position: int) -> None:
    ring = _ring("k1")
    token = encrypt(b"secret value", ring, AAD)
    blob = bytearray(base64.urlsafe_b64decode(token[3:] + "=="))
    blob[position] ^= 0x01
    tampered = "v1:" + base64.urlsafe_b64encode(bytes(blob)).decode().rstrip("=")
    with pytest.raises(CryptoError):
        decrypt(tampered, ring, AAD)


@pytest.mark.parametrize(
    "token", ["", "v2:abcd", "v1:", "v1:!!!", "v1:" + "A" * 10, "plain"]
)
def test_malformed_tokens_fail(token: str) -> None:
    with pytest.raises(CryptoError):
        decrypt(token, _ring("k1"), AAD)


def test_rotation_with_rewrap() -> None:
    old = generate_key()
    new = generate_key()
    ring_old = Keyring.from_env_value(f"old:{old}")
    token = encrypt(b"secret", ring_old, AAD)
    ring_both = Keyring.from_env_value(f"new:{new},old:{old}")
    assert decrypt(token, ring_both, AAD) == b"secret"
    rotated = rewrap(token, ring_both, AAD)
    assert key_id(rotated) == "new"
    ring_new = Keyring.from_env_value(f"new:{new}")
    assert decrypt(rotated, ring_new, AAD) == b"secret"
    with pytest.raises(CryptoError):
        decrypt(token, ring_new, AAD)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "nokey",
        "k1:not-base64!!",
        "k1:" + base64.urlsafe_b64encode(b"short").decode(),
        "bad id:" + generate_key(),
        "k1:" + generate_key() + ",k1:" + generate_key(),
    ],
)
def test_invalid_keyring_rejected(value: str) -> None:
    with pytest.raises(CryptoError):
        Keyring.from_env_value(value)


def test_keyring_repr_hides_keys() -> None:
    key = generate_key()
    ring = Keyring.from_env_value(f"k1:{key}")
    assert key not in repr(ring)
    assert base64.urlsafe_b64decode(key + "=").hex() not in repr(ring)
