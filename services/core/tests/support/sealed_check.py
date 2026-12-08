"""Check that a raw column value is a sealed ``v1:`` envelope (#511).

Tests used to assert that a plaintext word was not in the raw value, but
random base64url ciphertext can contain any short word ("Maya"), so those
checks failed now and then. This checks the shape instead: ``v1:``, then
base64url only, version byte 1, and at least the smallest envelope
:mod:`jarvis_guardian.crypto` writes. A stored plaintext can't pass it, and
no ciphertext can fail it.
"""

from __future__ import annotations

import base64
import binascii
import re

_ENVELOPE = re.compile(r"v1:[A-Za-z0-9_-]+={0,2}")
# header (version, kid length, a 1-byte kid) + wrap nonce + wrapped key
# (32 + 16 tag) + data nonce + data tag; the data itself may be empty.
MIN_ENVELOPE_BYTES = 3 + 12 + 32 + 16 + 12 + 16


def is_envelope(value: object) -> bool:
    """Whether ``value`` is a well-formed ``v1:`` sealed envelope."""
    if not isinstance(value, str) or not _ENVELOPE.fullmatch(value):
        return False
    body = value[3:]
    try:
        blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except (binascii.Error, ValueError):
        return False
    return len(blob) >= MIN_ENVELOPE_BYTES and blob[0] == 1
