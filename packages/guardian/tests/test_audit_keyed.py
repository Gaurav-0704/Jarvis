"""Keyed audit hashes (#18, ADR 0015): HMAC chain, v1 prefix, no downgrade."""

from __future__ import annotations

import dataclasses
import hashlib
import os
from datetime import UTC, datetime, timedelta

import pytest

from jarvis_guardian.audit import (
    AuditKeys,
    AuditRecord,
    compute_hash,
    next_record,
    verify_chain,
)

T0 = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
KEYS = AuditKeys.derive({"a1": os.urandom(32), "a0": os.urandom(32)}, "a1")


def _extend(
    chain: list[AuditRecord], n: int, keys: AuditKeys | None
) -> list[AuditRecord]:
    prev = chain[-1] if chain else None
    for i in range(n):
        prev = next_record(
            prev,
            owner_id="o",
            ts=T0 + timedelta(seconds=len(chain) + i),
            actor="system",
            action="x",
            target="user:o",
            details={"i": i},
            keys=keys,
        )
        chain.append(prev)
    return chain


def test_keyed_chain_verifies_with_the_keys_only() -> None:
    chain = _extend([], 4, KEYS)
    assert all(r.kid == "a1" for r in chain)
    assert verify_chain(chain, keys=KEYS).ok
    no_keys = verify_chain(chain)
    assert not no_keys.ok and no_keys.reason == "entry is keyed with an unknown key id"


def test_keyed_hash_is_not_plain_sha256() -> None:
    rec = _extend([], 1, KEYS)[0]
    assert rec.hash != compute_hash(dataclasses.replace(rec, kid=None))


def test_v1_prefix_then_keyed_entries_verify_together() -> None:
    chain = _extend(_extend([], 3, None), 3, KEYS)
    assert [r.kid for r in chain] == [None, None, None, "a1", "a1", "a1"]
    assert chain[3].prev_hash == chain[2].hash  # the v1 prefix is pinned
    assert verify_chain(chain, keys=KEYS).ok


def test_editing_the_v1_prefix_breaks_the_keyed_part() -> None:
    chain = _extend(_extend([], 3, None), 2, KEYS)
    forged = dataclasses.replace(chain[1], details={"i": 99})
    chain[1] = dataclasses.replace(forged, hash=compute_hash(forged))
    # Even recomputing the rest of the v1 prefix can't reach the keyed entry.
    nxt = dataclasses.replace(chain[2], prev_hash=chain[1].hash)
    chain[2] = dataclasses.replace(nxt, hash=compute_hash(nxt))
    result = verify_chain(chain, keys=KEYS)
    assert not result.ok and result.first_bad_seq == 4


def test_no_downgrade_after_a_keyed_entry() -> None:
    chain = _extend([], 2, KEYS)
    with pytest.raises(ValueError, match="keyed"):
        _extend(chain, 1, None)
    # A forged unkeyed entry appended by hand fails verification.
    draft = AuditRecord(
        owner_id="o",
        seq=3,
        ts=T0 + timedelta(seconds=9),
        actor="a",
        action="b",
        target="user:o",
        prev_hash=chain[-1].hash,
    )
    forged = dataclasses.replace(draft, hash=compute_hash(draft))
    result = verify_chain([*chain, forged], keys=KEYS)
    assert not result.ok and result.reason == "unkeyed entry after a keyed one"
    assert verify_chain(chain, keys=KEYS).ok  # control


def test_key_id_is_covered_by_the_hash() -> None:
    chain = _extend([], 2, KEYS)
    swapped = dataclasses.replace(chain[1], kid="a0")
    assert not verify_chain([chain[0], swapped], keys=KEYS).ok


def test_rotation_old_key_still_verifies() -> None:
    old = AuditKeys(chain=KEYS.chain, checkpoint=KEYS.checkpoint, primary="a0")
    chain = _extend(_extend([], 2, old), 2, KEYS)
    assert [r.kid for r in chain] == ["a0", "a0", "a1", "a1"]
    assert verify_chain(chain, keys=KEYS).ok
    only_new = AuditKeys(chain={"a1": KEYS.chain["a1"]}, checkpoint={}, primary="a1")
    assert not verify_chain(chain, keys=only_new).ok


def test_derived_keys_differ_and_are_deterministic() -> None:
    master = os.urandom(32)
    a = AuditKeys.derive({"k": master}, "k")
    b = AuditKeys.derive({"k": master}, "k")
    assert a.chain["k"] == b.chain["k"] and a.checkpoint["k"] == b.checkpoint["k"]
    assert a.chain["k"] != a.checkpoint["k"] != master
    assert len(a.chain["k"]) == len(hashlib.sha256().digest())
    assert "k" in repr(a) and master.hex() not in repr(a)
    with pytest.raises(ValueError, match="primary"):
        AuditKeys.derive({"k": master}, "x")
