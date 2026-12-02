"""Audit log writer and verifier (Postgres-backed).

Only services code calls :func:`append` (core endpoints, and later the
executor). The target is a typed id (:class:`~jarvis_guardian.dlp.Ref`);
id fields in details are ``Ref`` values too, and every other string goes
through the data-loss filter. Agents get no handle to it. Appends for one
owner are serialised with a transaction-scoped advisory lock, so concurrent
writers can't fork the chain. The ``(owner_id, seq)`` unique constraint backs this up.

The lock wait is bounded (:data:`LOCK_TIMEOUT`). If the entry can't be
written, :func:`append` raises :class:`AuditWriteError` and the caller's
transaction is aborted: an action whose audit entry fails doesn't happen.

Keyed hashes (#18, ADR 0015): once :func:`configure` has the audit keys,
every new entry is HMAC-chained (v2). A process without the keys can't
append to a chain that already has a keyed entry (:class:`AuditWriteError`),
so a misconfigured process fails closed instead of writing unkeyed entries.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from jarvis_core.db.locks import LockTimeoutError, lock_owner
from jarvis_core.db.models import AuditLogEntry
from jarvis_guardian.audit import (
    AuditKeys,
    AuditRecord,
    VerifyResult,
    next_record,
    verify_chain,
)
from jarvis_guardian.crypto import Keyring
from jarvis_guardian.dlp import Ref, redact_obj

# Seed for advisory lock keys, so audit locks can't collide with others.
_LOCK_NAMESPACE = 0x4A41  # "JA"
LOCK_TIMEOUT = "5s"


class AuditWriteError(RuntimeError):
    """The audit entry couldn't be written; the action must not happen."""


_keys: AuditKeys | None = None
_configured = False


def configure(keyring: Keyring | None) -> None:
    """Set (or clear) the audit keys for this process (``JARVIS_AUDIT_KEYS``)."""
    global _keys, _configured
    _keys = None if keyring is None else AuditKeys.derive(keyring.keys, keyring.primary)
    _configured = True


def keys() -> AuditKeys | None:
    """The audit keys. A process that never called :func:`configure` (a
    command-line tool) reads them from its settings on first use."""
    if not _configured:
        from jarvis_core.settings import get_settings

        configure(get_settings().audit_keyring())
    return _keys


def _to_record(row: AuditLogEntry) -> AuditRecord:
    return AuditRecord(
        owner_id=str(row.owner_id),
        seq=row.seq,
        ts=row.ts,
        actor=row.actor,
        action=row.action,
        target=row.target,
        details=row.details,
        prev_hash=row.prev_hash,
        hash=row.hash,
        kid=row.hash_kid,
    )


def _lock_owner(session: Session, owner_id: uuid.UUID) -> None:
    try:
        lock_owner(session, _LOCK_NAMESPACE, owner_id, timeout=LOCK_TIMEOUT)
    except LockTimeoutError as exc:
        msg = "audit log is busy; the action was not taken"
        raise AuditWriteError(msg) from exc


def append(
    session: Session,
    *,
    owner_id: uuid.UUID,
    actor: str,
    action: str,
    target: str,
    details: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> AuditLogEntry:
    """Append one entry to ``owner_id``'s chain (in the caller's transaction).

    ``target`` must be a typed id such as ``task:<uuid>`` (``ValueError``
    otherwise): it's never free text, so it isn't filtered and can't be
    mangled. In ``details``, :class:`Ref` values pass unchanged and every
    other string goes through the data-loss filter, so the permanent record
    never holds card numbers, OTPs, passwords, etc.
    """
    target = Ref(target)
    details = redact_obj(dict(details or {}))
    _lock_owner(session, owner_id)
    last = session.scalars(
        select(AuditLogEntry)
        .where(AuditLogEntry.owner_id == owner_id)
        .order_by(AuditLogEntry.seq.desc())
        .limit(1)
    ).first()
    try:
        record = next_record(
            _to_record(last) if last else None,
            owner_id=str(owner_id),
            ts=now or datetime.now(UTC),
            actor=actor,
            action=action,
            target=target,
            details=details,
            keys=keys(),
        )
    except ValueError as exc:  # keyed chain, no keys here
        msg = "audit keys are not configured; the action was not taken"
        raise AuditWriteError(msg) from exc
    row = AuditLogEntry(
        owner_id=owner_id,
        seq=record.seq,
        ts=record.ts,
        actor=record.actor,
        action=record.action,
        target=record.target,
        details=dict(record.details),
        prev_hash=record.prev_hash,
        hash=record.hash,
        hash_kid=record.kid,
    )
    session.add(row)
    session.flush()
    return row


def verify(
    session: Session, owner_id: uuid.UUID, *, expected_head: str | None = None
) -> VerifyResult:
    """Verify ``owner_id``'s full chain as stored."""
    rows = session.scalars(
        select(AuditLogEntry)
        .where(AuditLogEntry.owner_id == owner_id)
        .order_by(AuditLogEntry.seq)
    ).all()
    return verify_chain(
        [_to_record(r) for r in rows], expected_head=expected_head, keys=keys()
    )


def ref(value: object) -> Ref | None:
    """A typed id field for audit details and log extras (``None`` stays
    ``None``): ``ref(row.id)``, ``ref(response.request_id)``."""
    return None if value is None else Ref(str(value))
