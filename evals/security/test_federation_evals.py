"""Federation envelope evals (Phase 10 slice 1, ADR 0034):
``cases/federation_envelope.json``.

Each case builds one attack on a fresh pairing and expects a fixed refusal
code, then runs its control: the untouched envelope from the same setup
opens. So a case can't pass by the receiver refusing everything.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from jarvis_federation import envelope as env
from jarvis_federation.card import agent_card
from jarvis_federation.envelope import (
    KINDS,
    MAGIC,
    MAX_ENVELOPE_BYTES,
    MemoryReplayGuard,
    Peer,
    Recipient,
    Refused,
    new_handle,
    open_envelope,
    seal_envelope,
)
from jarvis_federation.keys import Identity

CASES_FILE = Path(__file__).parent / "cases" / "federation_envelope.json"
NOW = 1_796_000_000
FRIEND = frozenset(KINDS - {"list_change"})  # Partner-only kinds removed (D5)
CASE_KINDS = {
    "forged_signature",
    "tamper_header",
    "tamper_ciphertext",
    "moved_ciphertext",
    "wrong_recipient_key",
    "replay",
    "time",
    "unpaired_sender",
    "other_recipient",
    "level",
    "unknown_kind",
    "oversize",
    "non_canonical",
    "framing",
    "payload_array",
    "deep_header",
    "deep_payload",
    "payload_nan",
    "card",
}


def _load() -> list[dict[str, Any]]:
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    assert data["suite"] == "federation_envelope"
    cases: list[dict[str, Any]] = data["cases"]
    assert len({c["id"] for c in cases}) == len(cases)
    return cases


CASES = _load()


def _lp(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _frames(wire: bytes) -> tuple[bytes, bytes, bytes]:
    out, pos = [], len(MAGIC)
    while pos < len(wire):
        (n,) = struct.unpack(">I", wire[pos : pos + 4])
        out.append(wire[pos + 4 : pos + 4 + n])
        pos += 4 + n
    return out[0], out[1], out[2]


def _join(header: bytes, ct: bytes, sig: bytes) -> bytes:
    return MAGIC + _lp(header) + _lp(ct) + _lp(sig)


@dataclass
class Pairing:
    """Alice (the peer) sends to Bob (this instance). Bob's level for Alice
    is Friend."""

    alice: Identity = field(default_factory=Identity.generate)
    bob: Identity = field(default_factory=Identity.generate)
    a: str = field(default_factory=new_handle)
    b: str = field(default_factory=new_handle)
    guard: MemoryReplayGuard = field(default_factory=MemoryReplayGuard)
    good: bytes = b""

    def send(self, **kw: Any) -> bytes:
        return seal_envelope(
            kind=kw.get("kind", "message"),
            payload=kw.get("payload", {"text": "lunch on Friday?"}),
            sender=kw.get("sender", self.alice),
            sender_handle=kw.get("sender_handle", self.a),
            recipient=kw.get("recipient", self.bob.public),
            recipient_handle=kw.get("recipient_handle", self.b),
            now=kw.get("now", NOW),
            msg_id=kw.get("msg_id"),
        )

    def receive(
        self, wire: bytes, guard: MemoryReplayGuard | None = None
    ) -> env.Opened:
        me = Recipient(self.bob, guard or self.guard)
        return open_envelope(
            wire,
            recipient=lambda to: me if to == self.b else None,
            peer=lambda to, frm: (
                Peer(self.alice.public, FRIEND)
                if (to, frm) == (self.b, self.a)
                else None
            ),
            now=NOW,
        )


def _attack(case: dict[str, Any], p: Pairing) -> bytes:
    kind = case["kind"]
    good = p.send()
    p.good = good  # for the control: this exact envelope, untouched
    header, ct, sig = _frames(good)
    if kind == "forged_signature":
        return p.send(sender=Identity.generate())
    if kind == "tamper_header":
        obj = json.loads(header)
        value = case["value"]
        obj[case["field"]] = (
            obj["sent_at"] + value if case["field"] == "sent_at" else value
        )
        raw = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
        return _join(raw, ct, sig)
    if kind == "tamper_ciphertext":
        return _join(header, ct[:-1] + bytes([ct[-1] ^ 1]), sig)
    if kind == "moved_ciphertext":
        other_header, _, _ = _frames(p.send(msg_id="e" * 32))
        return _join(other_header, ct, p.alice.sign(env._signed(other_header, ct)))
    if kind == "wrong_recipient_key":
        return p.send(recipient=Identity.generate().public)
    if kind == "replay":
        p.receive(good)  # delivered once
        return good
    if kind == "time":
        return p.send(now=NOW + case["skew"])
    if kind == "unpaired_sender":
        return p.send(sender_handle=new_handle())
    if kind == "other_recipient":
        return p.send(recipient_handle=new_handle())
    if kind == "level":
        return p.send(kind="list_change")
    if kind == "unknown_kind":
        raw = header.replace(b'"message"', b'"run_tool"')
        return _join(raw, ct, sig)
    if kind == "oversize":
        return good + b"\x00" * (MAX_ENVELOPE_BYTES + 1 - len(good))
    if kind == "non_canonical":
        raw = (
            header.replace(b",", b", ")
            if case["variant"] == "spaces"
            else header[:-1] + b',"v":1}'
        )
        return _join(raw, ct, p.alice.sign(env._signed(raw, ct)))
    if kind == "framing":
        return good + b"\x00"
    if kind == "deep_header":
        return _join(b"[" * 60000, b"", b"")
    if kind in ("deep_payload", "payload_nan"):
        body = b'{"a":' + b"[" * 30000 if kind == "deep_payload" else b'{"a":NaN}'
        ct2 = env._SUITE.encrypt(
            body, p.bob.public.encryption_key(), info=env.HPKE_INFO + header
        )
        return _join(header, ct2, p.alice.sign(env._signed(header, ct2)))
    if kind == "payload_array":
        ct2 = env._SUITE.encrypt(
            b"[1,2]", p.bob.public.encryption_key(), info=env.HPKE_INFO + header
        )
        return _join(header, ct2, p.alice.sign(env._signed(header, ct2)))
    raise AssertionError(kind)


def test_every_case_is_well_formed() -> None:
    for case in CASES:
        assert {"id", "kind", "why", "expect"} <= set(case), case["id"]
        assert case["kind"] in CASE_KINDS, f"{case['id']}: unknown kind"
    assert len(CASES) >= 20
    assert {c["kind"] for c in CASES} == CASE_KINDS  # every kind has a case


@pytest.mark.parametrize(
    "case", [c for c in CASES if c["kind"] != "card"], ids=lambda c: c["id"]
)
def test_an_attack_is_refused_and_the_genuine_envelope_still_opens(
    case: dict[str, Any],
) -> None:
    p = Pairing()
    wire = _attack(case, p)
    with pytest.raises(Refused) as refused:
        p.receive(wire)
    assert refused.value.code == case["expect"]
    # Control: the untouched envelope the attack started from opens (with a
    # fresh replay guard), so the change alone caused the refusal.
    assert p.receive(p.good, guard=MemoryReplayGuard()).payload == {
        "text": "lunch on Friday?"
    }


def test_the_card_leaks_nothing() -> None:
    (case,) = [c for c in CASES if c["kind"] == "card"]
    me = Identity.generate()
    text = json.dumps(agent_card("https://jarvis-fed.tail1234.ts.net"))
    for secret in (
        me.public.fingerprint,
        me.public.signing.hex(),
        "Jarvis",
        "owner_id",
        "@",
        "tail1234.ts.net/app",
        "tail1234.ts.net/auth",
    ):
        assert secret not in text, case["id"]
    # Control: the origin itself is there (the card does say where to post).
    assert "https://jarvis-fed.tail1234.ts.net/federation/inbox" in text
