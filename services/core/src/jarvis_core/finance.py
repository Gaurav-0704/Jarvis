"""Facts for the Personal Finance department (Phase 3 slice 5).

The department never sees email. It sees lines **code** renders from the
quarantined inbox reader's typed items (ADR 0014): the kind, the amount and
currency, the date, and a short sender domain (``daily.email_item_line``).
Each line cites its ``email_item:<id>``, so suggestions keep provenance
(rule 6) and the verification desk checks them against these lines.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from jarvis_agents.life_admin import MAX_FACTS
from jarvis_core.daily import email_item_line
from jarvis_core.db.models import EmailItem, EmailMessage

FINANCE_KINDS = ("bill", "order")
PAST_DAYS = 30
FUTURE_DAYS = 90


def email_facts(db: Session, owner_id: uuid.UUID, today: date) -> list[tuple[str, str]]:
    """(source id, line) for the owner's open bills and orders that are due
    or arriving from ``PAST_DAYS`` ago to ``FUTURE_DAYS`` ahead (undated
    orders from the last ``PAST_DAYS``), soonest first, at most
    ``MAX_FACTS``."""
    rows = db.execute(
        select(EmailItem, EmailMessage)
        .join(EmailMessage, EmailMessage.id == EmailItem.email_id)
        .where(
            EmailItem.owner_id == owner_id,
            EmailMessage.owner_id == owner_id,
            EmailItem.status == "open",
            EmailItem.kind.in_(FINANCE_KINDS),
            or_(
                EmailItem.on_date.between(
                    today - timedelta(days=PAST_DAYS),
                    today + timedelta(days=FUTURE_DAYS),
                ),
                (EmailItem.on_date.is_(None))
                & (EmailItem.kind == "order")  # an undated bill says nothing useful
                & (EmailItem.created_at >= today - timedelta(days=PAST_DAYS)),
            ),
        )
        .order_by(EmailItem.on_date.nulls_last(), EmailItem.created_at)
        .limit(MAX_FACTS)
    ).all()
    return [
        (f"email_item:{item.id}", email_item_line(item, email)) for item, email in rows
    ]
