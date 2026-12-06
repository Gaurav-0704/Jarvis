"""Outbound rate limits (#70; defaults are owner decision 2026-12-05).

Counted per owner, in code, on every action, approved or not: per recipient
per hour and per day, per action kind per hour and per day, and a total per
hour. Checks are serialised per owner with a transaction-scoped advisory
lock, so two executions can't jointly pass a limit. A hit refuses the
action; nothing queues to run when the window resets.
"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from jarvis_core.db.models import OutboundEvent

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
_LOCK_NAMESPACE = 0x4558  # "EX"


@dataclass(frozen=True)
class Limits:
    """The limits; defaults per the owner's decision (2026-12-05)."""

    recipient_hour: int = 3
    recipient_day: int = 10
    kind_hour: int = 10
    kind_day: int = 30
    total_hour: int = 20


DEFAULT_LIMITS = Limits()


def recipient_digest(owner_id: uuid.UUID, recipient: str) -> str:
    """Keyed by owner, so the ledger holds no address and digests don't match
    across owners."""
    return hmac.new(
        owner_id.bytes, recipient.strip().lower().encode(), hashlib.sha256
    ).hexdigest()


def lock_owner(db: Session, owner_id: uuid.UUID) -> None:
    """Serialise limit checks for one owner (until the transaction ends)."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(:ns, :key)"),
        {"ns": _LOCK_NAMESPACE, "key": int.from_bytes(owner_id.bytes[:4], "big") >> 1},
    )


def _count(db: Session, owner_id: uuid.UUID, since: datetime, *where: object) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(OutboundEvent)
            .where(
                OutboundEvent.owner_id == owner_id,
                OutboundEvent.created_at > since,
                *where,  # type: ignore[arg-type]
            )
        )
        or 0
    )


def check_and_record(
    db: Session,
    *,
    owner_id: uuid.UUID,
    kind: str,
    recipients: list[str],
    approval_id: uuid.UUID | None,
    now: datetime,
    limits: Limits = DEFAULT_LIMITS,
) -> str | None:
    """Return a refusal code, or record the action (one ledger row per
    recipient, at least one) and return ``None``. Call with the owner lock
    held (:func:`lock_owner`)."""
    if _count(db, owner_id, now - HOUR) >= limits.total_hour:
        return "rate_total_hour"
    if _count(db, owner_id, now - HOUR, OutboundEvent.kind == kind) >= limits.kind_hour:
        return "rate_kind_hour"
    if _count(db, owner_id, now - DAY, OutboundEvent.kind == kind) >= limits.kind_day:
        return "rate_kind_day"
    digests = [recipient_digest(owner_id, r) for r in recipients]
    for digest in digests:
        match = OutboundEvent.recipient_digest == digest
        if _count(db, owner_id, now - HOUR, match) >= limits.recipient_hour:
            return "rate_recipient_hour"
        if _count(db, owner_id, now - DAY, match) >= limits.recipient_day:
            return "rate_recipient_day"
    entries: list[str | None] = list(digests) or [None]
    for entry in entries:
        db.add(
            OutboundEvent(
                owner_id=owner_id,
                approval_id=approval_id,
                kind=kind,
                recipient_digest=entry,
                created_at=now,
            )
        )
    db.flush()
    return None
