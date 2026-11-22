"""Hash-chain tests (issue #8): tampering, deletion, reordering are detected."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from jarvis_guardian.audit import (
    GENESIS,
    AuditRecord,
    compute_hash,
    next_record,
    verify_chain,
)

T0 = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)


def _chain(n: int, owner: str = "owner-1") -> list[AuditRecord]:
    records: list[AuditRecord] = []
    prev: AuditRecord | None = None
    for i in range(n):
        prev = next_record(
            prev,
            owner_id=owner,
            ts=T0 + timedelta(seconds=i),
            actor="executor",
            action="email.draft.create",
            target=f"draft:{i}",
            details={"i": i, "note": "café"},
        )
        records.append(prev)
    return records


def test_valid_chain_verifies() -> None:
    chain = _chain(5)
    assert chain[0].prev_hash == GENESIS
    assert [r.seq for r in chain] == [1, 2, 3, 4, 5]
    result = verify_chain(chain)
    assert result.ok
    assert result.checked == 5


def test_empty_chain_verifies() -> None:
    assert verify_chain([]).ok


def test_each_entry_links_previous() -> None:
    chain = _chain(3)
    assert chain[1].prev_hash == chain[0].hash
    assert chain[2].prev_hash == chain[1].hash


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("action", "email.send"),
        ("actor", "agent:jarvis"),
        ("target", "draft:other"),
        ("details", {"i": 2, "note": "edited"}),
        ("ts", T0 + timedelta(days=1)),
        ("owner_id", "owner-2"),
    ],
)
def test_tampered_field_detected(field: str, value: Any) -> None:
    chain = _chain(5)
    chain[2] = dataclasses.replace(chain[2], **{field: value})
    result = verify_chain(chain)
    assert not result.ok
    assert result.first_bad_seq == 3


def test_tampered_and_rehashed_entry_breaks_next_link() -> None:
    chain = _chain(5)
    forged = dataclasses.replace(chain[2], action="email.send")
    chain[2] = dataclasses.replace(forged, hash=compute_hash(forged))
    result = verify_chain(chain)
    assert not result.ok
    assert result.first_bad_seq == 4
    assert result.reason is not None
    assert "prev_hash" in result.reason


def test_deleted_middle_entry_detected() -> None:
    chain = _chain(5)
    del chain[2]
    result = verify_chain(chain)
    assert not result.ok
    assert result.first_bad_seq == 4


def test_deleted_first_entry_detected() -> None:
    result = verify_chain(_chain(3)[1:])
    assert not result.ok
    assert result.first_bad_seq == 2


def test_reordered_entries_detected() -> None:
    chain = _chain(5)
    chain[1], chain[2] = chain[2], chain[1]
    result = verify_chain(chain)
    assert not result.ok
    assert result.first_bad_seq == 3


def test_tail_truncation_detected_with_expected_head() -> None:
    chain = _chain(5)
    head = chain[-1].hash
    assert verify_chain(chain[:3]).ok  # undetectable without an anchor
    result = verify_chain(chain[:3], expected_head=head)
    assert not result.ok
    assert result.reason is not None
    assert "head" in result.reason


def test_inserted_entry_detected() -> None:
    chain = _chain(4)
    extra = next_record(
        chain[1],
        owner_id="owner-1",
        ts=T0,
        actor="executor",
        action="x",
        target="y",
    )
    chain.insert(2, extra)
    assert not verify_chain(chain).ok


def test_mixed_owner_rejected() -> None:
    a = _chain(2, "owner-1")
    b = _chain(1, "owner-2")
    assert not verify_chain([*a, *b]).ok
    with pytest.raises(ValueError, match="different owner"):
        next_record(a[-1], owner_id="owner-2", ts=T0, actor="x", action="y", target="z")


def test_naive_timestamp_rejected() -> None:
    with pytest.raises(ValueError, match="timezone"):
        next_record(
            None,
            owner_id="o",
            ts=datetime(2026, 1, 1),
            actor="x",
            action="y",
            target="z",
        )


def test_hash_independent_of_details_key_order() -> None:
    a = next_record(
        None,
        owner_id="o",
        ts=T0,
        actor="x",
        action="y",
        target="z",
        details={"a": 1, "b": 2},
    )
    b = next_record(
        None,
        owner_id="o",
        ts=T0,
        actor="x",
        action="y",
        target="z",
        details={"b": 2, "a": 1},
    )
    assert a.hash == b.hash


def test_timezone_normalised() -> None:
    plus_two = T0.astimezone(timezone(timedelta(hours=2)))
    a = next_record(None, owner_id="o", ts=T0, actor="x", action="y", target="z")
    b = next_record(None, owner_id="o", ts=plus_two, actor="x", action="y", target="z")
    assert a.hash == b.hash
