"""Hash-chained audit log primitives (CLAUDE.md rule 5).

Each owner has one chain. Entry ``n`` stores ``prev_hash`` (the hash of entry
``n-1``, or :data:`GENESIS` for the first) and its own ``hash``, which is the
SHA-256 of a canonical JSON encoding of every field except ``hash``. Changing,
removing, inserting, or reordering any entry breaks the chain from that point.

Truncating the newest entries can't be seen from the chain alone. Pass the last
known head hash (``expected_head``) to :func:`verify_chain` to detect it. The
database also rejects UPDATE/DELETE/TRUNCATE (see migration 0001).

This module only computes and checks hashes. Writing entries is done by
services code (executor, core). Agents never write audit records.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

GENESIS = "0" * 64
HASH_VERSION = 1


@dataclass(frozen=True)
class AuditRecord:
    """One audit entry, as stored."""

    owner_id: str
    seq: int
    ts: datetime
    actor: str
    action: str
    target: str
    details: Mapping[str, Any] = field(default_factory=dict)
    prev_hash: str = GENESIS
    hash: str = ""


@dataclass(frozen=True)
class VerifyResult:
    """Outcome of :func:`verify_chain`."""

    ok: bool
    checked: int
    first_bad_seq: int | None = None
    reason: str | None = None


def canonical_bytes(
    *,
    owner_id: str,
    seq: int,
    ts: datetime,
    actor: str,
    action: str,
    target: str,
    details: Mapping[str, Any],
    prev_hash: str,
) -> bytes:
    """Deterministic encoding of an entry's content (everything but ``hash``)."""
    if ts.tzinfo is None:
        msg = "audit timestamps must be timezone-aware"
        raise ValueError(msg)
    payload = {
        "v": HASH_VERSION,
        "owner_id": owner_id,
        "seq": seq,
        "ts": ts.astimezone(UTC).isoformat(timespec="microseconds"),
        "actor": actor,
        "action": action,
        "target": target,
        "details": details,
        "prev_hash": prev_hash,
    }
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def compute_hash(record: AuditRecord) -> str:
    """Return the SHA-256 hex digest of ``record``'s canonical content."""
    return hashlib.sha256(
        canonical_bytes(
            owner_id=record.owner_id,
            seq=record.seq,
            ts=record.ts,
            actor=record.actor,
            action=record.action,
            target=record.target,
            details=record.details,
            prev_hash=record.prev_hash,
        )
    ).hexdigest()


def next_record(
    prev: AuditRecord | None,
    *,
    owner_id: str,
    ts: datetime,
    actor: str,
    action: str,
    target: str,
    details: Mapping[str, Any] | None = None,
) -> AuditRecord:
    """Build the entry that follows ``prev`` (or the first entry if ``None``)."""
    if prev is not None and prev.owner_id != owner_id:
        msg = "previous entry belongs to a different owner"
        raise ValueError(msg)
    if ts.tzinfo is None:
        msg = "audit timestamps must be timezone-aware"
        raise ValueError(msg)
    draft = AuditRecord(
        owner_id=owner_id,
        seq=1 if prev is None else prev.seq + 1,
        ts=ts.astimezone(UTC),
        actor=actor,
        action=action,
        target=target,
        details=dict(details or {}),
        prev_hash=GENESIS if prev is None else prev.hash,
    )
    return AuditRecord(**{**draft.__dict__, "hash": compute_hash(draft)})


def verify_chain(
    records: Sequence[AuditRecord], *, expected_head: str | None = None
) -> VerifyResult:
    """Check one owner's chain, in ``seq`` order as stored.

    Reports the first entry that fails. ``expected_head`` (the last hash seen
    by a previous verification or checkpoint) detects removed tail entries.
    """
    prev_hash = GENESIS
    owner: str | None = None
    for index, rec in enumerate(records):
        expected_seq = index + 1
        if owner is None:
            owner = rec.owner_id
        if rec.owner_id != owner:
            return _bad(index, rec.seq, "entry belongs to another owner")
        if rec.seq != expected_seq:
            return _bad(index, rec.seq, f"sequence gap: expected {expected_seq}")
        if rec.prev_hash != prev_hash:
            return _bad(index, rec.seq, "prev_hash does not match previous entry")
        if compute_hash(rec) != rec.hash:
            return _bad(index, rec.seq, "hash does not match content")
        prev_hash = rec.hash
    if expected_head is not None and prev_hash != expected_head:
        return VerifyResult(
            ok=False,
            checked=len(records),
            first_bad_seq=len(records) + 1,
            reason="chain head does not match expected head (entries missing)",
        )
    return VerifyResult(ok=True, checked=len(records))


def _bad(index: int, seq: int, reason: str) -> VerifyResult:
    return VerifyResult(ok=False, checked=index, first_bad_seq=seq, reason=reason)
