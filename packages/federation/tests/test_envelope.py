"""The end-to-end envelope (ADR 0034 decision 2): every refusal has a
positive control, the same envelope accepted when nothing is wrong."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

import pytest

from jarvis_federation import envelope as env
from jarvis_federation.envelope import (
    KINDS,
    MAGIC,
    MAX_ENVELOPE_BYTES,
    SEEN_SECONDS,
    WINDOW_SECONDS,
    Header,
    MemoryReplayGuard,
    Peer,
    Recipient,
    Refused,
    new_handle,
    open_envelope,
    parse_header,
    seal_envelope,
)
from jarvis_federation.keys import Identity

NOW = 1_796_000_000


@dataclass
class Pair:
    """Alice and Bob, paired: each knows the other's keys and handle."""

    alice: Identity = field(default_factory=Identity.generate)
    bob: Identity = field(default_factory=Identity.generate)
    a: str = field(default_factory=new_handle)  # Alice's handle in this pairing
    b: str = field(default_factory=new_handle)
    kinds: frozenset[str] = KINDS

    def send(self, payload: dict[str, object] | None = None, **kw: object) -> bytes:
        args: dict[str, object] = {
            "kind": "message",
            "payload": payload if payload is not None else {"text": "hi"},
            "sender": self.alice,
            "sender_handle": self.a,
            "recipient": self.bob.public,
            "recipient_handle": self.b,
            "now": NOW,
        }
        args.update(kw)
        return seal_envelope(**args)  # type: ignore[arg-type]

    def receive(
        self, wire: bytes, now: int = NOW, guard: MemoryReplayGuard | None = None
    ) -> env.Opened:
        me = Recipient(self.bob, guard or MemoryReplayGuard())
        return open_envelope(
            wire,
            recipient=lambda to: me if to == self.b else None,
            peer=lambda to, frm: (
                Peer(self.alice.public, self.kinds)
                if (to, frm) == (self.b, self.a)
                else None
            ),
            now=now,
        )


def _frames(wire: bytes) -> list[bytes]:
    out, pos = [], len(MAGIC)
    while pos < len(wire):
        (n,) = struct.unpack(">I", wire[pos : pos + 4])
        out.append(wire[pos + 4 : pos + 4 + n])
        pos += 4 + n
    return out


def _lp(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _join(header: bytes, ct: bytes, sig: bytes) -> bytes:
    return MAGIC + _lp(header) + _lp(ct) + _lp(sig)


def test_a_good_envelope_opens() -> None:
    p = Pair()
    opened = p.receive(p.send({"text": "lunch?", "n": 2}))
    assert opened.payload == {"text": "lunch?", "n": 2}
    assert opened.header.sender == p.a and opened.header.kind == "message"


def test_the_ciphertext_hides_the_payload() -> None:
    p = Pair()
    wire = p.send({"text": "the secret plan"})
    assert b"secret plan" not in wire


def test_a_forged_signature_is_refused() -> None:
    p = Pair()
    mallory = Identity.generate()
    with pytest.raises(Refused, match="bad_signature"):
        p.receive(p.send(sender=mallory))  # right handles, wrong signing key
    p.receive(p.send())  # control


def test_a_tampered_header_is_refused() -> None:
    p = Pair()
    header, ct, sig = _frames(p.send())
    changed = header.replace(b'"message"', b'"unpaired"')
    with pytest.raises(Refused, match="bad_signature"):
        p.receive(_join(changed, ct, sig))


def test_a_ciphertext_moved_under_another_header_is_refused() -> None:
    """Re-signed by the real sender (a bug in the sender, say): HPKE's
    info still binds the ciphertext to the header it was made under."""
    p = Pair()
    _h1, ct1, _ = _frames(p.send(msg_id="a" * 32))
    h2, _, _ = _frames(p.send(msg_id="b" * 32))
    resigned = p.alice.sign(env._signed(h2, ct1))
    with pytest.raises(Refused, match="undecryptable"):
        p.receive(_join(h2, ct1, resigned))


def test_a_tampered_ciphertext_is_refused() -> None:
    p = Pair()
    header, ct, sig = _frames(p.send())
    flipped = ct[:-1] + bytes([ct[-1] ^ 1])
    with pytest.raises(Refused, match="bad_signature"):
        p.receive(_join(header, flipped, sig))


def test_for_another_recipient_is_refused() -> None:
    p = Pair()
    with pytest.raises(Refused, match="not_for_me"):
        p.receive(p.send(recipient_handle=new_handle()))


def test_an_unpaired_sender_is_refused() -> None:
    p = Pair()
    with pytest.raises(Refused, match="unknown_peer"):
        p.receive(p.send(sender_handle=new_handle()))


def test_a_kind_the_peers_level_does_not_allow_is_refused() -> None:
    p = Pair(kinds=frozenset({"message"}))
    with pytest.raises(Refused, match="kind_not_allowed"):
        p.receive(p.send(kind="list_change"))
    p.receive(p.send(kind="message"))  # control


def test_an_unknown_kind_cannot_be_sent_or_received() -> None:
    p = Pair()
    with pytest.raises(ValueError, match="kind"):
        p.send(kind="run_tool")
    header, ct, sig = _frames(p.send())
    unknown = header.replace(b'"message"', b'"run_tool"')
    with pytest.raises(Refused, match="unknown_kind"):
        p.receive(_join(unknown, ct, sig))


@pytest.mark.parametrize("skew", [WINDOW_SECONDS + 1, -(WINDOW_SECONDS + 1)])
def test_outside_the_time_window_is_refused(skew: int) -> None:
    p = Pair()
    with pytest.raises(Refused, match="bad_time"):
        p.receive(p.send(now=NOW + skew))
    p.receive(p.send(now=NOW + (WINDOW_SECONDS if skew > 0 else -WINDOW_SECONDS)))


def test_a_replay_is_refused_for_the_whole_window() -> None:
    p = Pair()
    guard = MemoryReplayGuard()
    wire = p.send(now=NOW)
    p.receive(wire, now=NOW, guard=guard)
    with pytest.raises(Refused, match="replay"):
        p.receive(wire, now=NOW, guard=guard)
    # At the far edge of the window the id is still remembered...
    guard.purge(NOW + WINDOW_SECONDS)
    with pytest.raises(Refused, match="replay"):
        p.receive(wire, now=NOW + WINDOW_SECONDS, guard=guard)
    # ...and once it has expired, the time check refuses it instead.
    guard.purge(NOW + SEEN_SECONDS + 1)
    with pytest.raises(Refused, match="bad_time"):
        p.receive(wire, now=NOW + SEEN_SECONDS + 1, guard=guard)


def test_oversize_and_malformed_wires_are_refused() -> None:
    p = Pair()
    with pytest.raises(Refused, match="too_large"):
        p.receive(b"x" * (MAX_ENVELOPE_BYTES + 1))
    for bad in (b"", b"JFE0" + p.send()[4:], p.send() + b"\x00", p.send()[:-3]):
        with pytest.raises(Refused, match="malformed"):
            p.receive(bad)
    with pytest.raises(ValueError, match="payload too large"):
        p.send({"text": "x" * env.MAX_PAYLOAD_BYTES})


def test_only_the_canonical_header_encoding_is_accepted() -> None:
    h = Header("message", "c" * 32, NOW, new_handle(), new_handle())
    raw = h.to_bytes()
    assert parse_header(raw) == h
    spaced = raw.replace(b",", b", ")
    duplicate = raw[:-1] + b',"v":1}'
    as_float = raw.replace(f'"sent_at":{NOW}'.encode(), f'"sent_at":{NOW}.0'.encode())
    for bad in (spaced, duplicate, as_float):
        with pytest.raises(Refused, match="malformed"):
            parse_header(bad)


def test_a_payload_that_is_not_an_object_is_refused() -> None:
    p = Pair()
    header, _, _ = _frames(p.send())
    ct = env._SUITE.encrypt(
        b"[1,2]", p.bob.public.encryption_key(), info=env.HPKE_INFO + header
    )
    sig = p.alice.sign(env._signed(header, ct))
    with pytest.raises(Refused, match="bad_payload"):
        p.receive(_join(header, ct, sig))


def test_a_refusal_carries_only_its_code() -> None:
    p = Pair()
    try:
        p.receive(p.send({"text": "private words"}, sender=Identity.generate()))
    except Refused as exc:
        assert str(exc) == "bad_signature"
        assert exc.args == ("bad_signature",)


def test_nan_is_refused_on_both_sides() -> None:
    p = Pair()
    with pytest.raises(ValueError, match="JSON"):
        p.send({"x": float("nan")})


def test_a_deeply_nested_header_is_refused_not_raised() -> None:
    """Review blocker: 60,000 brackets before any key check used to raise
    RecursionError from the JSON parser."""
    p = Pair()
    with pytest.raises(Refused, match="malformed"):
        p.receive(_join(b"[" * 60000, b"", b""))
    with pytest.raises(Refused, match="malformed"):
        parse_header(b'{"' + b"[" * 600)  # over the header cap


def test_an_unknown_handle_costs_a_signature_check_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Coordinator's review of #323: a paired and an unknown handle do the
    same work (ADR 0034 section 2)."""
    calls: list[bytes] = []

    class Counting:
        def verify(self, signature: bytes, data: bytes) -> bool:
            calls.append(data)
            return False

    monkeypatch.setattr(env, "_DUMMY_PEER", Counting())
    p = Pair()
    with pytest.raises(Refused, match="unknown_peer"):
        p.receive(p.send(sender_handle=new_handle()))
    with pytest.raises(Refused, match="not_for_me"):
        p.receive(p.send(recipient_handle=new_handle()))
    assert len(calls) == 2
    p.receive(p.send())  # control: a paired sender uses its real key
    assert len(calls) == 2


def test_the_time_window_is_checked_before_any_handle_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Coordinator's re-review of #323: a stale envelope with an unknown
    handle is refused on time alone, with no recipient or peer lookup and no
    throwaway-key check (ADR 0034 section 2, step 5 before steps 6-9). The
    paired-handle bad_time tests above would pass with either order."""
    lookups: list[str] = []
    dummy: list[bytes] = []

    class Counting:
        def verify(self, signature: bytes, data: bytes) -> bool:
            dummy.append(data)
            return False

    monkeypatch.setattr(env, "_DUMMY_PEER", Counting())
    p = Pair()
    me = Recipient(p.bob, MemoryReplayGuard())

    def recipient(to: str) -> Recipient | None:
        lookups.append("recipient")
        return me if to == p.b else None

    def peer(to: str, frm: str) -> Peer | None:
        lookups.append("peer")
        return Peer(p.alice.public, KINDS) if (to, frm) == (p.b, p.a) else None

    def receive(wire: bytes) -> env.Opened:
        return open_envelope(wire, recipient=recipient, peer=peer, now=NOW)

    stale = NOW - WINDOW_SECONDS - 1
    for wire in (
        p.send(sender_handle=new_handle(), now=stale),  # unknown sender
        p.send(recipient_handle=new_handle(), now=stale),  # unknown recipient
    ):
        with pytest.raises(Refused, match="bad_time"):
            receive(wire)
    assert lookups == [] and dummy == []
    # Control: the same unknown sender in time is looked up and costs a
    # throwaway check before it is refused.
    with pytest.raises(Refused, match="unknown_peer"):
        receive(p.send(sender_handle=new_handle()))
    assert lookups == ["recipient", "peer"] and len(dummy) == 1
