"""The Inbox (#391): the owner's recent synced emails, newest first, with the
items the reader found in each.

Display data only. Subjects and senders are untrusted text; the app shows
them as plain text (no links, no HTML). The body is not listed: opening an
email (``GET /email/{id}``) shows its visible text. Owner-scoped; a session
is required.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select

from jarvis_core.api.common import Cursor, Limit, Page, encode_cursor, keyset_desc
from jarvis_core.api.google import EmailItemOut
from jarvis_core.auth.deps import CurrentPrincipal, DbSession, require_principal
from jarvis_core.daily import short_domain
from jarvis_core.db.models import EmailItem, EmailMessage
from jarvis_core.google.categories import MAX_LOOKUPS

SUBJECT_MAX = 200  # characters of a subject in the list; the email screen has it all

SkipReason = Literal["category", "lookup_failed"]

router = APIRouter(
    prefix="/email", tags=["email"], dependencies=[Depends(require_principal)]
)


class InboxEmailOut(BaseModel):
    """One row of the Inbox."""

    id: uuid.UUID
    received_at: datetime
    sender_domain: str
    subject: str
    read_status: str  # pending, read, skipped or failed
    # Why a skipped email wasn't read: its Promotions/Social category, or the
    # category lookup gave up (google/categories.py, MAX_LOOKUPS). None
    # unless skipped.
    skip_reason: SkipReason | None
    items: list[EmailItemOut]


def skip_reason(row: EmailMessage) -> SkipReason | None:
    """Why ``row`` was skipped. Only a lookup that gave up leaves a skipped
    row with ``MAX_LOOKUPS`` failures; one that later succeeds stops counting
    below that. A row deleted in Gmail before its lookup (404) can't be told
    apart without a stored reason, so it reads as ``category``."""
    if row.read_status != "skipped":
        return None
    return "lookup_failed" if row.category_lookups >= MAX_LOOKUPS else "category"


def capped(subject: str) -> str:
    """The subject, cut to ``SUBJECT_MAX`` characters with an ellipsis."""
    if len(subject) <= SUBJECT_MAX:
        return subject
    return subject[: SUBJECT_MAX - 1] + "…"


@router.get("")
def list_emails(
    principal: CurrentPrincipal,
    db: DbSession,
    cursor: Cursor = None,
    limit: Limit = 30,
) -> Page[InboxEmailOut]:
    """Recent emails, newest received first."""
    rows = list(
        db.scalars(
            keyset_desc(
                select(EmailMessage).where(EmailMessage.owner_id == principal.user_id),
                EmailMessage.received_at,
                EmailMessage.id,
                cursor,
                limit,
            )
        )
    )
    shown = rows[:limit]
    items: dict[uuid.UUID, list[EmailItemOut]] = {r.id: [] for r in shown}
    if shown:
        for i in db.scalars(
            select(EmailItem)
            .where(
                EmailItem.owner_id == principal.user_id,
                EmailItem.email_id.in_(list(items)),
            )
            .order_by(EmailItem.created_at)
        ):
            items[i.email_id].append(
                EmailItemOut(
                    id=i.id,
                    kind=i.kind,
                    on_date=i.on_date.isoformat() if i.on_date else None,
                    at_time=i.at_time,
                    amount=i.amount,
                    currency=i.currency,
                    status=i.status,
                )
            )
    nxt = (
        encode_cursor(shown[-1].received_at, shown[-1].id)
        if len(rows) > limit and shown
        else None
    )
    return Page[InboxEmailOut](
        items=[
            InboxEmailOut(
                id=r.id,
                received_at=r.received_at,
                sender_domain=short_domain(r.sender_domain),
                subject=capped(r.subject),
                read_status=r.read_status,
                skip_reason=skip_reason(r),
                items=items[r.id],
            )
            for r in shown
        ],
        next_cursor=nxt,
    )
