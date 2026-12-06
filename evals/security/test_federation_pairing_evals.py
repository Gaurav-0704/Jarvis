"""Federation pairing evals (Phase 10 slice 3, ADR 0034 decision 4):
``cases/federation_pairing.json``. Each case is refused; its control, the
well-formed version, passes. End-to-end cases live in
``services/core/tests/test_federation_pairing.py``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from jarvis_core.actions import peer_name
from jarvis_core.federation_pairing import peer_origin_problem
from jarvis_federation.keys import Identity
from jarvis_federation.pairing import (
    Invite,
    InviteError,
    commitment,
    compact_fingerprint,
    invite_key,
    mac_matches,
    new_code,
    new_nonce,
    parse_invite,
    request_mac,
)

CASES_FILE = Path(__file__).parent / "cases" / "federation_pairing.json"
OWN = "https://bob-fed.tail2222.ts.net"


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "federation_pairing"
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    return cases


CASES = _load()


def _valid_invite() -> str:
    lookup, secret = new_code()
    fp = compact_fingerprint(Identity.generate().public.fingerprint)
    return Invite("alice-fed.tail1111.ts.net", fp, lookup, secret).to_string()


def _refused(case: dict[str, Any], value: str) -> bool:
    kind = case["kind"]
    if kind == "name":
        try:
            peer_name(value)
        except ValueError:
            return True
        return False
    if kind == "invite":
        fp = compact_fingerprint(Identity.generate().public.fingerprint)
        text = _valid_invite() if value == "valid" else value.replace("{fp}", fp)
        try:
            parse_invite(text)
        except InviteError:
            return True
        return False
    if kind == "origin":
        return peer_origin_problem(value, OWN) is not None
    key = invite_key(new_code()[1])
    if kind == "mac":
        body = b'{"handle":"aaaaaaaaaaaaaaaaaaaaaaaaaa","step":"commit"}'
        mac = request_mac(key, body)
        sent = body.replace(b"aaaa", b"bbbb", 1) if value == "edit" else body
        return not mac_matches(key, sent, mac)
    if kind == "commit":
        n = new_nonce()
        revealed = new_nonce() if value == "other" else n
        return commitment(revealed) != commitment(n)
    raise AssertionError(kind)


def test_every_case_is_well_formed() -> None:
    for case in CASES:
        assert {"id", "kind", "why", "value", "control"} <= set(case), case["id"]
    assert len(CASES) >= 10


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_a_case_is_refused_and_its_control_passes(case: dict[str, Any]) -> None:
    assert _refused(case, case["value"]), case["why"]
    assert not _refused(case, case["control"]), "control"
