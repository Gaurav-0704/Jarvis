"""Opaque session tokens. Only a SHA-256 hash is stored."""

from __future__ import annotations

import hashlib
import hmac
import secrets

TOKEN_PREFIX = "jvs_"  # noqa: S105  # a public prefix, not a secret


def new_session_token() -> str:
    """Return a new random session token (256 bits)."""
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> bytes:
    """Hash a token for storage and lookup."""
    return hashlib.sha256(token.encode("utf-8")).digest()


def tokens_equal(given: str, expected: str) -> bool:
    """Constant-time string comparison."""
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))
