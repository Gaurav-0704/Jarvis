"""Identity keys and rotation (ADR 0034 decision 1)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

import pytest

from jarvis_federation.keys import (
    Identity,
    IdentityError,
    PublicIdentity,
    fingerprint,
    handover,
    verify_handover,
)

AT = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def test_fingerprint_shape_and_binding() -> None:
    a = Identity.generate().public
    fp = a.fingerprint
    assert re.fullmatch(r"([A-Z2-7]{4} ){7}[A-Z2-7]{4}", fp)
    # Each key changes it; the order of the two keys matters.
    b = Identity.generate().public
    assert fingerprint(a.signing, b.encryption) != fp
    assert fingerprint(a.encryption, a.signing) != fp


def test_private_keys_never_show_in_repr_or_str() -> None:
    me = Identity.generate()
    text = repr(me) + str(me)
    assert me.signing_private.hex() not in text
    assert me.encryption_private.hex() not in text
    assert me.public.fingerprint in text  # positive control: something is shown


def test_round_trip_from_stored_bytes() -> None:
    me = Identity.generate()
    again = Identity(me.signing_private, me.encryption_private)
    assert again.public == me.public


@pytest.mark.parametrize(
    ("signing", "encryption"), [(b"\x00" * 31, b"\x01" * 32), (b"\x00" * 32, b"")]
)
def test_malformed_public_keys_are_refused(signing: bytes, encryption: bytes) -> None:
    with pytest.raises(IdentityError):
        PublicIdentity(signing, encryption)


def test_a_handover_from_the_old_key_names_the_new_one() -> None:
    old, new = Identity.generate(), Identity.generate()
    statement, sig = handover(old, new.public, AT)
    assert verify_handover(old.public, statement, sig) == new.public


def test_a_handover_from_another_key_or_edited_is_refused() -> None:
    old, new, other = Identity.generate(), Identity.generate(), Identity.generate()
    statement, sig = handover(old, new.public, AT)
    # Signed by someone else.
    forged, forged_sig = handover(other, new.public, AT)
    with pytest.raises(IdentityError):
        verify_handover(old.public, forged, forged_sig)
    # Edited after signing: the new keys swapped for an attacker's.
    body = json.loads(statement)
    attacker = Identity.generate().public
    body["new_signing"] = __import__("base64").b64encode(attacker.signing).decode()
    edited = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    with pytest.raises(IdentityError):
        verify_handover(old.public, edited, sig)
    # Positive control: the untouched statement still verifies.
    assert verify_handover(old.public, statement, sig) == new.public


@pytest.mark.parametrize(
    "encryption",
    [
        b"\x00" * 32,
        b"\x01" + b"\x00" * 31,
        bytes.fromhex(
            "e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b800"
        ),
    ],
)
def test_low_order_encryption_keys_are_refused(encryption: bytes) -> None:
    """A peer can't register a key that gives no shared secret (review)."""
    signing = Identity.generate().public.signing
    with pytest.raises(IdentityError, match="unusable"):
        PublicIdentity(signing, encryption)
    PublicIdentity(signing, Identity.generate().public.encryption)  # control
