"""Disconnect Google = delete, with a deletion receipt (#164).

Master brief: "My data ... is deleted when I disconnect a service" and
"Disconnect = delete, with a deletion receipt".

1. Revoke the grant at Google (best effort; the outcome is on the receipt).
   No transaction is open during that call.
2. In one transaction, with the connection row locked (so a sync or reader
   run that finishes afterwards finds nothing to write to): delete the
   tokens, every synced email, every item the reader found, the checklist
   lines that pointed at them, pending OAuth states and queued Google jobs.
3. Append ``google.disconnect`` to the owner's hash-chained audit log with
   the counts, and store a receipt that names that entry (sequence and
   hash). The receipt holds counts and codes only, so it can outlive the
   data it describes.

Not covered here: database backups (Phase 6 sets their retention) and
anything Google itself keeps.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit
from jarvis_core.db.models import (
    ChecklistItem,
    DeletionReceipt,
    EmailItem,
    EmailMessage,
    GoogleConnection,
    Job,
    OAuthState,
)
from jarvis_core.google.client import GoogleClient
from jarvis_core.google.connection import NotConnectedError, lock_connection
from jarvis_core.settings import Settings
from jarvis_guardian import egress
from jarvis_guardian.dlp import Ref

GOOGLE_JOB_KINDS = ("gmail_sync", "email_read")


def _count_delete(db: Session, model: type, *where: ColumnElement[bool]) -> int:
    count = db.scalar(select(func.count()).select_from(model).where(*where)) or 0
    db.execute(delete(model).where(*where))
    return int(count)


def disconnect(
    factory: sessionmaker[Session],
    settings: Settings,
    client: GoogleClient,
    *,
    owner_id: uuid.UUID,
    actor: str,
    now: datetime | None = None,
) -> DeletionReceipt:
    """Revoke, delete everything synced from Google, and return the receipt.
    Raises :class:`NotConnectedError` if there is nothing to disconnect."""
    with factory() as db, db.begin():
        row = db.scalar(
            select(GoogleConnection).where(GoogleConnection.owner_id == owner_id)
        )
        if row is None:
            raise NotConnectedError
        connection_id = row.id
        refresh = row.refresh_token
    if settings.google_configured():
        with egress.acting_for(owner_id):
            revocation = "revoked" if client.revoke(refresh) else "failed"
    else:
        revocation = "not_configured"
    at = now or datetime.now(UTC)
    with factory() as db, db.begin():
        row = lock_connection(db, owner_id, connection_id)
        if row is None:
            raise NotConnectedError  # another disconnect won
        counts = {
            "checklist_items": _count_delete(
                db,
                ChecklistItem,
                ChecklistItem.owner_id == owner_id,
                ChecklistItem.ref.like("email_item:%"),
            ),
            "email_items": _count_delete(db, EmailItem, EmailItem.owner_id == owner_id),
            "email_messages": _count_delete(
                db, EmailMessage, EmailMessage.owner_id == owner_id
            ),
            "oauth_states": _count_delete(
                db, OAuthState, OAuthState.owner_id == owner_id
            ),
            "jobs": _count_delete(
                db,
                Job,
                Job.owner_id == owner_id,
                Job.kind.in_(GOOGLE_JOB_KINDS),
                Job.status.in_(("queued", "running")),
            ),
            "tokens": 1,
        }
        db.delete(row)
        db.flush()
        entry = audit.append(
            db,
            owner_id=owner_id,
            actor=actor,
            action="google.disconnect",
            target=Ref.of("google_connection", connection_id),
            details={"deleted": counts, "revocation": revocation},
            now=at,
        )
        receipt = DeletionReceipt(
            owner_id=owner_id,
            service="google",
            counts=counts,
            revocation=revocation,
            audit_seq=entry.seq,
            audit_hash=entry.hash,
        )
        db.add(receipt)
        db.flush()
    return receipt
