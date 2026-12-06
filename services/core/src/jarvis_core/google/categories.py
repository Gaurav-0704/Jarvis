"""One-time Promotions/Social check for mail stored before #350.

Mail synced before #350 was stored without its Gmail labels, so the sync
couldn't tell Promotions and Social from the rest. Migration 0041 marks
those still-pending rows ``categories_checked = false``; the reader never
takes an unchecked row. Each sync job then looks up to ``BATCH`` of them up
(``messages.get`` with ``format=minimal``: label ids only, under the
read-only scope) and:

- Promotions or Social: marked ``skipped`` (never read);
- anything else: marked checked, left ``pending`` for the reader;
- deleted in Gmail since (404): marked ``skipped``. Its category can't be
  known any more and the owner's rule is "never read Promotions or Social",
  so it fails closed: it stays stored, it just isn't read;
- a failed lookup (rate limit, 5xx): left unchecked, looked up next time;
  after ``MAX_LOOKUPS`` failed lookups it is marked ``skipped`` (fails
  closed, as for a deleted one). Rows with fewer failures go first, so
  failing rows can't fill every batch.

Idempotent: only unchecked pending rows are looked up, and the write
re-checks both under the connection lock (a disconnect in between wins and
nothing is written). No transaction spans a Google call. Audited as
``google.sync.categories`` with counts only.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import audit, jobs
from jarvis_core.db.models import EmailMessage
from jarvis_core.google import mail
from jarvis_core.google.client import (
    GoogleAuthError,
    GoogleClient,
    GoogleError,
    MessageGoneError,
)
from jarvis_core.google.connection import lock_connection
from jarvis_guardian.dlp import Ref

ACTOR = "system:gmail_sync"
BATCH = 50  # lookups per sync job
MAX_LOOKUPS = 5  # failed lookups before an email is skipped unread

Verdict = Literal["read", "skip", "gone"]


@dataclass(frozen=True)
class CategoryResult:
    """What one pass did (counts only)."""

    readable: int = 0
    not_read: int = 0
    gone: int = 0
    unfetched: int = 0


def check(
    factory: sessionmaker[Session],
    owner_id: uuid.UUID,
    connection_id: uuid.UUID,
    token: str,
    client: GoogleClient,
    *,
    now: datetime,
) -> CategoryResult:
    """Look up the category of up to ``BATCH`` unchecked pending emails.
    Raises ``GoogleAuthError`` to the caller, like the sync."""
    with factory() as db, db.begin():
        rows = db.execute(
            select(EmailMessage.id, EmailMessage.gmail_id)
            .where(
                EmailMessage.owner_id == owner_id,
                EmailMessage.read_status == "pending",
                EmailMessage.categories_checked.is_(False),
            )
            .order_by(EmailMessage.category_lookups, EmailMessage.received_at.desc())
            .limit(BATCH)
        ).all()
    if not rows:
        return CategoryResult()
    found: dict[uuid.UUID, Verdict] = {}
    failed: list[uuid.UUID] = []
    for email_id, gmail_id in rows:
        try:
            labels = client.labels(token, gmail_id)
        except GoogleAuthError:
            raise
        except MessageGoneError:
            found[email_id] = "gone"
            continue
        except GoogleError:
            failed.append(email_id)
            continue
        found[email_id] = "skip" if mail.in_unread_category(labels) else "read"
    with factory() as db, db.begin():
        conn = lock_connection(db, owner_id, connection_id)
        if conn is None or conn.status != "active":
            return CategoryResult()  # disconnected meanwhile: nothing written
        counts = {"read": 0, "skip": 0, "gone": 0, "gave_up": 0}
        for row in db.scalars(
            select(EmailMessage)
            .where(
                EmailMessage.owner_id == owner_id,
                EmailMessage.id.in_(failed),
                EmailMessage.read_status == "pending",
                EmailMessage.categories_checked.is_(False),
            )
            .with_for_update()
        ):
            row.category_lookups += 1
            if row.category_lookups >= MAX_LOOKUPS:
                row.categories_checked = True
                row.read_status = "skipped"
                counts["gave_up"] += 1
        if found:
            for row in db.scalars(
                select(EmailMessage)
                .where(
                    EmailMessage.owner_id == owner_id,
                    EmailMessage.id.in_(list(found)),
                    EmailMessage.read_status == "pending",
                    EmailMessage.categories_checked.is_(False),
                )
                .with_for_update()
            ):
                verdict = found[row.id]
                row.categories_checked = True
                if verdict != "read":
                    row.read_status = "skipped"
                counts[verdict] += 1
        db.flush()
        audit.append(
            db,
            owner_id=owner_id,
            actor=ACTOR,
            action="google.sync.categories",
            target=Ref.of("google_connection", conn.id),
            details={
                "checked": counts["read"] + counts["skip"] + counts["gone"],
                "not_read": counts["skip"],
                "gone": counts["gone"],
                "unfetched": len(failed),
                "gave_up": counts["gave_up"],
            },
            now=now,
        )
        if counts["read"]:
            jobs.enqueue(
                db, owner_id=owner_id, kind="email_read", key=f"cat-{uuid.uuid4()}"
            )
    return CategoryResult(
        readable=counts["read"],
        not_read=counts["skip"],
        gone=counts["gone"],
        unfetched=len(failed),
    )
