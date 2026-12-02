"""Hash-chained audit log primitives (CLAUDE.md rule 5).

Each owner has one chain. Entry ``n`` stores ``prev_hash`` (the hash of entry
``n-1``, or :data:`GENESIS` for the first) and its own ``hash`` over a
canonical JSON encoding of every field except ``hash``. Changing, removing,
inserting, or reordering any entry breaks the chain from that point.

Two hash versions (#18, ADR 0015):

* **v1** (``kid`` is ``None``): SHA-256. Anyone with write access to the
  database could recompute it.
* **v2** (``kid`` set): HMAC-SHA256 with a chain key derived from the audit
  key ``kid`` (:class:`AuditKeys`), which lives in the environment, not the
  database. The key id is inside the hashed content.

A chain may start with v1 entries (written before the keys were set) and
continue with v2; the first v2 entry's ``prev_hash`` pins the whole v1
prefix under the key. After the first v2 entry every entry must be v2: a v1
entry after it fails verification, so no one can append unkeyed entries.

Truncating the newest entries can't be seen from the chain alone. Pass the last
known head hash (``expected_head``) to :func:`verify_chain` to detect it. The
database also rejects UPDATE/DELETE/TRUNCATE (see migration 0001).

This module only computes and checks hashes. Writing entries is done by
services code (executor, core). Agents never write audit records.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

GENESIS = "0" * 64
HASH_VERSION = 1  # plain SHA-256
KEYED_HASH_VERSION = 2  # HMAC-SHA256 with a chain key
_CHAIN_INFO = b"jarvis audit chain v2"
_CHECKPOINT_INFO = b"jarvis audit checkpoint v1"


def _derive(master: bytes, info: bytes) -> bytes:
    """HKDF-SHA256 (RFC 5869) with an empty salt, one 32-byte block."""
    prk = hmac.new(bytes(32), master, hashlib.sha256).digest()
    return hmac.new(prk, info + bytes([1]), hashlib.sha256).digest()


@dataclass(frozen=True)
class AuditKeys:
    """Keys derived from the audit keyring: a chain key and a checkpoint
    signing key per key id. ``primary`` signs new entries and checkpoints;
    every id verifies (key rotation)."""

    chain: Mapping[str, bytes] = field(repr=False)
    checkpoint: Mapping[str, bytes] = field(repr=False)
    primary: str

    @classmethod
    def derive(cls, masters: Mapping[str, bytes], primary: str) -> AuditKeys:
        """Derive both keys for every master key (``kid -> 32 bytes``)."""
        if primary not in masters:
            msg = "primary audit key id not in keyring"
            raise ValueError(msg)
        return cls(
            chain={k: _derive(v, _CHAIN_INFO) for k, v in masters.items()},
            checkpoint={k: _derive(v, _CHECKPOINT_INFO) for k, v in masters.items()},
            primary=primary,
        )

    def __repr__(self) -> str:
        return f"AuditKeys(ids={sorted(self.chain)}, primary={self.primary!r})"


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
    kid: str | None = None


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
    kid: str | None = None,
) -> bytes:
    """Deterministic encoding of an entry's content (everything but ``hash``).
    A keyed (v2) entry also covers its key id."""
    if ts.tzinfo is None:
        msg = "audit timestamps must be timezone-aware"
        raise ValueError(msg)
    payload: dict[str, Any] = {
        "v": HASH_VERSION if kid is None else KEYED_HASH_VERSION,
        "owner_id": owner_id,
        "seq": seq,
        "ts": ts.astimezone(UTC).isoformat(timespec="microseconds"),
        "actor": actor,
        "action": action,
        "target": target,
        "details": details,
        "prev_hash": prev_hash,
    }
    if kid is not None:
        payload["kid"] = kid
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


class UnknownKeyError(KeyError):
    """A keyed entry names a key id that isn't configured."""


def compute_hash(record: AuditRecord, keys: AuditKeys | None = None) -> str:
    """The hex hash of ``record``'s canonical content: SHA-256 for v1, the
    HMAC with chain key ``record.kid`` for v2 (needs ``keys``)."""
    content = canonical_bytes(
        owner_id=record.owner_id,
        seq=record.seq,
        ts=record.ts,
        actor=record.actor,
        action=record.action,
        target=record.target,
        details=record.details,
        prev_hash=record.prev_hash,
        kid=record.kid,
    )
    if record.kid is None:
        return hashlib.sha256(content).hexdigest()
    if keys is None or record.kid not in keys.chain:
        raise UnknownKeyError(record.kid)
    return hmac.new(keys.chain[record.kid], content, hashlib.sha256).hexdigest()


def next_record(
    prev: AuditRecord | None,
    *,
    owner_id: str,
    ts: datetime,
    actor: str,
    action: str,
    target: str,
    details: Mapping[str, Any] | None = None,
    keys: AuditKeys | None = None,
) -> AuditRecord:
    """Build the entry that follows ``prev`` (or the first entry if ``None``).

    With ``keys`` the entry is keyed (v2, primary key). Without them it is
    v1, which is refused once the chain has a keyed entry (no downgrade).
    """
    if prev is not None and prev.owner_id != owner_id:
        msg = "previous entry belongs to a different owner"
        raise ValueError(msg)
    if keys is None and prev is not None and prev.kid is not None:
        msg = "the chain is keyed: audit keys are required to append"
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
        kid=None if keys is None else keys.primary,
    )
    return AuditRecord(**{**draft.__dict__, "hash": compute_hash(draft, keys)})


def verify_chain(
    records: Sequence[AuditRecord],
    *,
    expected_head: str | None = None,
    keys: AuditKeys | None = None,
) -> VerifyResult:
    """Check one owner's chain, in ``seq`` order as stored.

    Reports the first entry that fails. ``expected_head`` (the last hash seen
    by a previous verification or checkpoint) detects removed tail entries.
    Keyed entries need ``keys``; a v1 entry after a keyed one fails.
    """
    prev_hash = GENESIS
    owner: str | None = None
    keyed = False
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
        if keyed and rec.kid is None:
            return _bad(index, rec.seq, "unkeyed entry after a keyed one")
        keyed = keyed or rec.kid is not None
        try:
            expected = compute_hash(rec, keys)
        except UnknownKeyError:
            return _bad(index, rec.seq, "entry is keyed with an unknown key id")
        if not hmac.compare_digest(expected, rec.hash):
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
