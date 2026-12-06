"""Pairing crypto (Phase 10 slice 3, ADR 0034 decision 4)."""

from __future__ import annotations

import pytest

from jarvis_federation.keys import Identity
from jarvis_federation.pairing import (
    Invite,
    InviteError,
    commitment,
    compact_fingerprint,
    invite_key,
    lookup_hash,
    mac_matches,
    new_code,
    new_nonce,
    parse_invite,
    request_mac,
    verification_number,
)


def _invite() -> Invite:
    lookup, secret = new_code()
    fp = compact_fingerprint(Identity.generate().public.fingerprint)
    return Invite("jarvis-fed.tail1111.ts.net", fp, lookup, secret)


def test_an_invite_round_trips_and_forgives_spacing_and_case() -> None:
    invite = _invite()
    text = invite.to_string()
    assert text.startswith("jarvis-invite:v1:jarvis-fed.tail1111.ts.net:")
    assert parse_invite(text) == invite
    head, code = text.rsplit(":", 1)
    messy = "  " + head + ":" + " " + code.replace("-", " - ").lower() + " "
    assert parse_invite(messy) == invite


@pytest.mark.parametrize(
    "bad",
    [
        "https://jarvis-fed.tail1111.ts.net/app/#invite=ABCD",
        "jarvis-invite:v2:a.example:" + "A" * 32 + ":ABCD-EFGH-JKMN",
        "jarvis-invite:v1:a.example:" + "A" * 31 + ":ABCD-EFGH-JKMN",
        "jarvis-invite:v1:a.example:" + "A" * 32 + ":ABCD-EFGH-JKM",
        "jarvis-invite:v1:a.example:" + "A" * 32 + ":ABCD-EFGH-JKM0",  # no 0
        "jarvis-invite:v1:localhost:" + "A" * 32 + ":ABCD-EFGH-JKMN",
        "jarvis-invite:v1:10.0.0.5:" + "A" * 32 + ":ABCD-EFGH-JKMN",
        "jarvis-invite:v1:a.example:443:" + "A" * 32 + ":ABCD-EFGH-JKMN",
    ],
)
def test_malformed_invites_are_refused(bad: str) -> None:
    with pytest.raises(InviteError):
        parse_invite(bad)
    parse_invite(_invite().to_string())  # control


def test_the_mac_binds_the_exact_request_to_the_whole_code() -> None:
    key = invite_key(new_code()[1])
    body = b'{"step":"commit"}'
    mac = request_mac(key, body)
    assert mac_matches(key, body, mac)
    assert not mac_matches(key, body + b" ", mac)
    assert not mac_matches(invite_key(new_code()[1]), body, mac)


def test_the_lookup_is_stored_hashed() -> None:
    lookup, _ = new_code()
    assert lookup.encode() not in lookup_hash(lookup)
    assert lookup_hash(lookup) == lookup_hash(lookup)


def test_the_verification_number_depends_on_everything() -> None:
    secret = invite_key(new_code()[1])
    a = compact_fingerprint(Identity.generate().public.fingerprint)
    b = compact_fingerprint(Identity.generate().public.fingerprint)
    n_a, n_b = new_nonce(), new_nonce()
    number = verification_number(secret, a, b, n_a, n_b)
    assert len(number) == 6 and number.isdigit()
    assert verification_number(secret, a, b, n_a, n_b) == number
    others = {
        verification_number(invite_key(new_code()[1]), a, b, n_a, n_b),
        verification_number(secret, b, a, n_a, n_b),  # order matters
        verification_number(secret, a, b, new_nonce(), n_b),
        verification_number(secret, a, b, n_a, new_nonce()),
    }
    assert number not in others


def test_the_commitment_hides_and_binds_the_nonce() -> None:
    n = new_nonce()
    assert commitment(n) == commitment(n)
    assert commitment(n) != commitment(new_nonce())
    assert n not in commitment(n)
